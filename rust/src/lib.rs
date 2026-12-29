//! Native implementations of the hottest functions in iommi: iommi.evaluate, the Namespace merge
//! behind setdefaults_path, and a few small dict helpers.
//!
//! This is the module `iommi._rust`. It is only used when settings.IOMMI_EXPERIMENTAL_RUST is on,
//! see iommi/rust.py. Each Python module that has native twins hands over what the native code
//! needs with an init_* function, and then replaces its own functions.
//!
//! The native functions handle the common cases. Everything else is delegated back to the Python
//! implementation, so there is one source of truth for the uncommon paths and the error messages.
#![forbid(unsafe_code)]

use pyo3::exceptions::{PyAttributeError, PyRecursionError, PyRuntimeError, PyTypeError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyCFunction, PyDict, PyList, PyString, PyTuple};

type Any<'py> = Bound<'py, PyAny>;

/// Native recursion doesn't hit the recursion limit of Python, so a data structure that contains
/// itself would overflow the stack. Namespaces are a handful of levels deep.
const MAX_DEPTH: usize = 100;

fn check_depth(depth: usize) -> PyResult<()> {
    if depth > MAX_DEPTH {
        Err(PyRecursionError::new_err("maximum recursion depth exceeded in iommi._rust"))
    } else {
        Ok(())
    }
}

// --- What the native code needs from Python ----------------------------------------------------

struct Builtins {
    dict_type: Py<PyAny>,
    function_type: Py<PyAny>,
    /// dict.__new__, which makes a Namespace without calling its __init__
    dict_new: Py<PyAny>,
    /// object.__getattribute__: the signature cache must not be found on a base class or on the
    /// function of a bound method, which is what a normal attribute lookup would do
    object_getattribute: Py<PyAny>,
    dict_items: Py<PyAny>,
    dict_keys: Py<PyAny>,
    dict_values: Py<PyAny>,
    match_cache: Py<PyDict>,
}

struct NamespaceTypes {
    namespace: Py<PyAny>,
    empty: Py<PyAny>,
}

struct EvaluateFunctions {
    evaluate: Py<PyAny>,
    evaluate_strict: Py<PyAny>,
    evaluate_member: Py<PyAny>,
    evaluate_members: Py<PyAny>,
    evaluate_as_needed: Py<PyAny>,
    evaluate_as_needed_recursively: Py<PyAny>,
    get_signature: Py<PyAny>,
    matches: Py<PyAny>,
}

static BUILTINS: PyOnceLock<Builtins> = PyOnceLock::new();
static NAMESPACE: PyOnceLock<NamespaceTypes> = PyOnceLock::new();
static STRUCT: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EVALUATE: PyOnceLock<EvaluateFunctions> = PyOnceLock::new();
static REFINABLE_OBJECT: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

fn not_initialized(what: &str) -> PyErr {
    PyRuntimeError::new_err(format!("iommi._rust: {what}() has not been called"))
}

fn builtins(py: Python<'_>) -> PyResult<&Builtins> {
    BUILTINS.get_or_try_init(py, || {
        let dict_type = py.get_type::<PyDict>().into_any();
        let object_type = py.get_type::<PyAny>().into_any();
        Ok(Builtins {
            function_type: py.import("types")?.getattr("FunctionType")?.unbind(),
            dict_new: dict_type.getattr("__new__")?.unbind(),
            object_getattribute: object_type.getattr("__getattribute__")?.unbind(),
            dict_items: dict_type.getattr("items")?.unbind(),
            dict_keys: dict_type.getattr("keys")?.unbind(),
            dict_values: dict_type.getattr("values")?.unbind(),
            dict_type: dict_type.unbind(),
            match_cache: PyDict::new(py).unbind(),
        })
    })
}

/// Everything most of the functions need
struct Context<'a> {
    b: &'a Builtins,
    ns: &'a NamespaceTypes,
}

fn context(py: Python<'_>) -> PyResult<Context<'_>> {
    Ok(Context {
        b: builtins(py)?,
        ns: NAMESPACE.get(py).ok_or_else(|| not_initialized("init_namespace"))?,
    })
}

fn evaluate_functions(py: Python<'_>) -> PyResult<&EvaluateFunctions> {
    EVALUATE.get(py).ok_or_else(|| not_initialized("init_evaluate"))
}

/// init_struct(Struct)
#[pyfunction]
fn init_struct(py: Python<'_>, strukt: Py<PyAny>) {
    let _ = STRUCT.set(py, strukt);
}

/// init_namespace(Namespace, EMPTY)
#[pyfunction]
fn init_namespace(py: Python<'_>, namespace: Py<PyAny>, empty: Py<PyAny>) {
    let _ = NAMESPACE.set(py, NamespaceTypes { namespace, empty });
}

/// init_evaluate(evaluate=..., ...): the Python implementations, for the cases that are delegated back
#[pyfunction]
#[pyo3(signature = (*, evaluate, evaluate_strict, evaluate_member, evaluate_members, evaluate_as_needed, evaluate_as_needed_recursively, get_signature, matches))]
#[allow(clippy::too_many_arguments)]
fn init_evaluate(
    py: Python<'_>,
    evaluate: Py<PyAny>,
    evaluate_strict: Py<PyAny>,
    evaluate_member: Py<PyAny>,
    evaluate_members: Py<PyAny>,
    evaluate_as_needed: Py<PyAny>,
    evaluate_as_needed_recursively: Py<PyAny>,
    get_signature: Py<PyAny>,
    matches: Py<PyAny>,
) {
    let _ = EVALUATE.set(
        py,
        EvaluateFunctions {
            evaluate,
            evaluate_strict,
            evaluate_member,
            evaluate_members,
            evaluate_as_needed,
            evaluate_as_needed_recursively,
            get_signature,
            matches,
        },
    );
}

// --- Namespace ---------------------------------------------------------------------------------

#[inline]
fn find_dunder(text: &str) -> Option<usize> {
    // str::find builds a searcher first, which costs more than the search for strings this short
    text.as_bytes().windows(2).position(|w| w == b"__")
}

fn is_namespace(c: &Context, o: &Any<'_>) -> PyResult<bool> {
    o.is_instance(c.ns.namespace.bind(o.py()))
}

fn is_refinable_object(o: &Any<'_>) -> PyResult<bool> {
    // Imported when it's needed, like in Namespace.setitem_path: iommi.refinable imports the namespace module
    o.is_instance(REFINABLE_OBJECT.import(o.py(), "iommi.refinable", "RefinableObject")?)
}

/// A Namespace, without calling __init__
fn ns_new<'py>(c: &Context, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
    Ok(c.b.dict_new.bind(py).call1((c.ns.namespace.bind(py),))?.cast_into::<PyDict>()?)
}

/// Namespace(*mappings)
fn ns_from<'py>(c: &Context, py: Python<'py>, mappings: &[&Any<'py>], depth: usize) -> PyResult<Bound<'py, PyDict>> {
    let ns = ns_new(c, py)?;
    for mapping in mappings {
        ns_update(c, &ns, mapping, depth)?;
    }
    Ok(ns)
}

fn single<'py>(key: &Any<'py>, value: &Any<'py>) -> PyResult<Any<'py>> {
    let d = PyDict::new(key.py());
    d.set_item(key, value)?;
    Ok(d.into_any())
}

/// type_of_namespace(a, b)
fn construct<'py>(c: &Context, tp: &Any<'py>, a: &Any<'py>, b: &Any<'py>, depth: usize) -> PyResult<Any<'py>> {
    if tp.is(&c.ns.namespace) {
        Ok(ns_from(c, tp.py(), &[a, b], depth)?.into_any())
    } else {
        tp.call1((a, b))
    }
}

fn type_of_namespace<'py>(c: &Context, o: &Any<'py>) -> PyResult<Any<'py>> {
    if is_namespace(c, o)? {
        Ok(o.get_type().into_any())
    } else {
        Ok(c.ns.namespace.bind(o.py()).clone())
    }
}

/// The loop in Namespace.__init__ for one mapping. `slf` is always a Namespace that was created here.
fn ns_update<'py>(c: &Context, slf: &Bound<'py, PyDict>, mapping: &Any<'py>, depth: usize) -> PyResult<()> {
    check_depth(depth)?;
    let mapping = mapping
        .cast::<PyDict>()
        .map_err(|_| PyTypeError::new_err("Namespace arguments must be dicts"))?;
    for (k, v) in mapping.iter() {
        let simple = if v.is(&c.ns.empty) || find_dunder(k.cast::<PyString>()?.to_str()?).is_some() {
            false
        } else {
            match slf.get_item(&k)? {
                None => true,
                Some(existing) => existing.is_none(),
            }
        };
        if simple {
            slf.set_item(&k, &v)?;
        } else {
            ns_setitem_path(c, slf, &k, &v, depth + 1)?;
        }
    }
    Ok(())
}

/// Namespace.setitem_path
fn ns_setitem_path<'py>(c: &Context, slf: &Bound<'py, PyDict>, path: &Any<'py>, value: &Any<'py>, depth: usize) -> PyResult<()> {
    let py = slf.py();
    let text = path.cast::<PyString>()?.to_str()?;
    let (key, rest): (Any<'py>, Option<Any<'py>>) = match find_dunder(text) {
        None => (path.clone(), None),
        Some(i) => (PyString::new(py, &text[..i]).into_any(), Some(PyString::new(py, &text[i + 2..]).into_any())),
    };

    let value: Any<'py> = if value.is(&c.ns.empty) { ns_new(c, py)?.into_any() } else { value.clone() };

    let new: Any<'py> = match slf.get_item(&key)? {
        Some(e) if !e.is_none() => match &rest {
            Some(rest) => {
                let rest_dict = single(rest, &value)?;
                if e.cast::<PyDict>().is_ok() {
                    construct(c, &type_of_namespace(c, &e)?, &e, &rest_dict, depth)?
                } else if e.is_callable() {
                    ns_from(c, py, &[&single(intern!(py, "call_target").as_any(), &e)?, &rest_dict], depth)?.into_any()
                } else if is_refinable_object(&e)? {
                    e.getattr(intern!(py, "refine"))?.call((), Some(rest_dict.cast::<PyDict>()?))?
                } else {
                    // Unable to promote to Namespace, just overwrite
                    ns_from(c, py, &[&rest_dict], depth)?.into_any()
                }
            }
            None => {
                let is_shortcut = match e.getattr_opt(intern!(py, "shortcut"))? {
                    None => false,
                    Some(s) => s.is_truthy()?,
                };
                let call_target = intern!(py, "call_target").as_any();
                if is_shortcut {
                    // Avoid merging Shortcuts
                    value
                } else if e.cast::<PyDict>().is_ok() {
                    if value.cast::<PyDict>().is_ok() {
                        construct(c, &type_of_namespace(c, &e)?, &e, &value, depth)?
                    } else if value.is_callable() {
                        construct(c, &type_of_namespace(c, &e)?, &e, &single(call_target, &value)?, depth)?
                    } else {
                        value
                    }
                } else if is_refinable_object(&e)? {
                    if let Ok(kwargs) = value.cast::<PyDict>() {
                        e.getattr(intern!(py, "refine"))?.call((), Some(kwargs))?
                    } else {
                        value
                    }
                } else if e.is_callable() {
                    if value.cast::<PyDict>().is_ok() {
                        construct(c, &type_of_namespace(c, &value)?, &single(call_target, &e)?, &value, depth)?
                    } else {
                        value
                    }
                } else {
                    value
                }
            }
        },
        _ => match &rest {
            Some(rest) => ns_from(c, py, &[&single(rest, &value)?], depth)?.into_any(),
            None => value,
        },
    };

    slf.set_item(&key, &new)
}

/// setdefaults_path(__target__, *defaults, **kwargs)
fn setdefaults_path<'py>(py: Python<'py>, args: &Bound<'py, PyTuple>, kwargs: Option<&Bound<'py, PyDict>>) -> PyResult<Any<'py>> {
    let c = context(py)?;
    let n = args.len();
    if n < 1 {
        return Err(PyTypeError::new_err("setdefaults_path() missing 1 required positional argument: '__target__'"));
    }
    let target = args.get_item(0)?;
    let ns = ns_new(&c, py)?;
    if let Some(kwargs) = kwargs {
        ns_update(&c, &ns, kwargs.as_any(), 0)?;
    }
    for i in (1..n).rev() {
        ns_update(&c, &ns, &args.get_item(i)?, 0)?;
    }
    ns_update(&c, &ns, &target, 0)?;
    target.cast::<PyDict>()?.update(ns.as_mapping())?;
    Ok(target)
}

fn flatten_into<'py>(c: &Context, ns: &Any<'py>, prefix: Option<&Any<'py>>, out: &Bound<'py, PyList>, depth: usize) -> PyResult<()> {
    check_depth(depth)?;
    let ns = ns.cast::<PyDict>().map_err(|_| PyTypeError::new_err("flatten_items() needs a dict"))?;
    for (k, v) in ns.iter() {
        let path = match prefix {
            None => k,
            Some(prefix) => prefix.add(&k)?,
        };
        let nested = match v.cast::<PyDict>() {
            Ok(d) => !d.is_empty() && is_namespace(c, &v)?,
            Err(_) => false,
        };
        if nested {
            let sub_prefix = path.add(intern!(ns.py(), "__"))?;
            flatten_into(c, &v, Some(&sub_prefix), out, depth + 1)?;
        } else {
            out.append((&path, &v))?;
        }
    }
    Ok(())
}

/// refinable.flatten_items(namespace), as a list
#[pyfunction]
fn flatten_items<'py>(py: Python<'py>, namespace: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
    let c = context(py)?;
    let out = PyList::empty(py);
    flatten_into(&c, namespace, None, &out, 0)?;
    Ok(out)
}

// --- Struct and the dict helpers in iommi.base -------------------------------------------------

/// struct.merged(*dicts, **kwargs)
fn merged<'py>(py: Python<'py>, args: &Bound<'py, PyTuple>, kwargs: Option<&Bound<'py, PyDict>>) -> PyResult<Any<'py>> {
    let b = builtins(py)?;
    let strukt = STRUCT.get(py).ok_or_else(|| not_initialized("init_struct"))?.bind(py);
    if args.is_empty() {
        return strukt.call0();
    }
    let tp = args.get_item(0)?.get_type();
    let is_struct = tp.is(strukt);
    let result = if is_struct { strukt.call0()?.cast_into::<PyDict>()? } else { PyDict::new(py) };
    for d in args.iter() {
        match d.cast::<PyDict>() {
            Ok(d) => result.update(d.as_mapping())?,
            Err(_) => {
                // dict.update() takes more than dicts
                b.dict_type.bind(py).call_method1(intern!(py, "update"), (&result, &d))?;
            }
        }
    }
    if let Some(kwargs) = kwargs {
        result.update(kwargs.as_mapping())?;
    }
    if is_struct || tp.is(&b.dict_type) {
        Ok(result.into_any())
    } else {
        tp.call((), Some(&result))
    }
}

/// A dict, Namespace or Struct: these don't override the methods of dict. Their subclasses can, MemberBinder does.
fn is_plain_dict(b: &Builtins, o: &Any<'_>) -> bool {
    let py = o.py();
    let tp = o.get_type();
    tp.is(&b.dict_type) || NAMESPACE.get(py).is_some_and(|ns| tp.is(&ns.namespace)) || STRUCT.get(py).is_some_and(|strukt| tp.is(strukt))
}

/// type(container).items(container)
fn dict_view<'py>(c: &Any<'py>, name: &Bound<'py, PyString>, dict_method: fn(&Builtins) -> &Py<PyAny>) -> PyResult<Any<'py>> {
    let py = c.py();
    let b = builtins(py)?;
    if is_plain_dict(b, c) {
        dict_method(b).bind(py).call1((c,))
    } else {
        c.get_type().call_method1(name, (c,))
    }
}

/// base.items(container)
#[pyfunction]
fn items<'py>(py: Python<'py>, container: &Any<'py>) -> PyResult<Any<'py>> {
    dict_view(container, intern!(py, "items"), |b| &b.dict_items)
}

/// base.keys(container)
#[pyfunction]
fn keys<'py>(py: Python<'py>, container: &Any<'py>) -> PyResult<Any<'py>> {
    dict_view(container, intern!(py, "keys"), |b| &b.dict_keys)
}

/// base.values(container)
#[pyfunction]
fn values<'py>(py: Python<'py>, container: &Any<'py>) -> PyResult<Any<'py>> {
    dict_view(container, intern!(py, "values"), |b| &b.dict_values)
}

// --- evaluate ----------------------------------------------------------------------------------

fn is_callable_core(c: &Context, v: &Any<'_>) -> PyResult<bool> {
    if let Ok(d) = v.cast::<PyDict>() {
        if is_namespace(c, v)? && !d.contains(intern!(v.py(), "call_target"))? {
            return Ok(false);
        }
    }
    Ok(v.is_callable())
}

fn signature_from_kwargs_core<'py>(kwargs: &Bound<'py, PyDict>) -> PyResult<Any<'py>> {
    let keys = kwargs.keys();
    keys.sort()?;
    intern!(kwargs.py(), ",").call_method1(intern!(kwargs.py(), "join"), (keys,))
}

fn get_signature_core<'py>(c: &Context, func: &Any<'py>) -> PyResult<Any<'py>> {
    let py = func.py();
    let e = evaluate_functions(py)?;
    let name = intern!(py, "__iommi_declarative_signature");
    if func.get_type().is(&c.b.function_type) {
        // For a plain function a normal attribute lookup is the same thing as object.__getattribute__
        if let Some(signature) = func.getattr_opt(name)? {
            return Ok(signature);
        }
        return e.get_signature.bind(py).call1((func,));
    }
    match c.b.object_getattribute.bind(py).call1((func, name)) {
        Ok(signature) => Ok(signature),
        Err(error) if error.is_instance_of::<PyAttributeError>(py) => e.get_signature.bind(py).call1((func,)),
        Err(error) => Err(error),
    }
}

fn matches(c: &Context, caller: &Any<'_>, callee: &Any<'_>, match_empty: bool) -> PyResult<bool> {
    let py = caller.py();
    let cache = c.b.match_cache.bind(py);
    let key = (caller, callee, match_empty).into_pyobject(py)?;
    if let Some(cached) = cache.get_item(&key)? {
        return cached.is_truthy();
    }
    let result = evaluate_functions(py)?.matches.bind(py).call1((caller, callee, match_empty))?.is_truthy()?;
    cache.set_item(&key, result)?;
    Ok(result)
}

/// evaluate(), for a kwargs dict without the __signature/__strict/__match_empty parameters
fn evaluate_core<'py>(c: &Context, v: &Any<'py>, signature: Option<&Any<'py>>, strict: bool, match_empty: bool, kwargs: &Bound<'py, PyDict>) -> PyResult<Any<'py>> {
    let py = v.py();
    if !is_callable_core(c, v)? {
        return Ok(v.clone());
    }
    let signature = match signature {
        Some(signature) => signature.clone(),
        None => signature_from_kwargs_core(kwargs)?,
    };
    let callee = get_signature_core(c, v)?;
    if !callee.is_none() && matches(c, &signature, &callee, match_empty)? {
        return v.call((), Some(kwargs));
    }
    if strict {
        // The Python implementation builds the error message
        let all = kwargs.copy()?;
        all.set_item(intern!(py, "__strict"), true)?;
        all.set_item(intern!(py, "__match_empty"), match_empty)?;
        all.set_item(intern!(py, "__signature"), &signature)?;
        return evaluate_functions(py)?.evaluate.bind(py).call((v,), Some(&all));
    }
    Ok(v.clone())
}

fn has_special_keys(kwargs: &Bound<'_, PyDict>) -> PyResult<bool> {
    let py = kwargs.py();
    Ok(kwargs.contains(intern!(py, "__signature"))? || kwargs.contains(intern!(py, "__strict"))? || kwargs.contains(intern!(py, "__match_empty"))?)
}

fn kwargs_or_empty<'py>(py: Python<'py>, kwargs: Option<&Bound<'py, PyDict>>) -> Bound<'py, PyDict> {
    match kwargs {
        Some(kwargs) => kwargs.clone(),
        None => PyDict::new(py),
    }
}

/// evaluate(func_or_value, *, __signature=None, __strict=False, __match_empty=True, **kwargs)
fn evaluate<'py>(py: Python<'py>, args: &Bound<'py, PyTuple>, kwargs: Option<&Bound<'py, PyDict>>) -> PyResult<Any<'py>> {
    let c = context(py)?;
    if args.len() != 1 {
        return evaluate_functions(py)?.evaluate.bind(py).call(args, kwargs);
    }
    let v = args.get_item(0)?;
    if !is_callable_core(&c, &v)? {
        return Ok(v);
    }
    if let Some(kwargs) = kwargs {
        if has_special_keys(kwargs)? {
            let signature = kwargs.get_item(intern!(py, "__signature"))?.filter(|s| !s.is_none());
            let strict = match kwargs.get_item(intern!(py, "__strict"))? {
                Some(strict) => strict.is_truthy()?,
                None => false,
            };
            let match_empty = match kwargs.get_item(intern!(py, "__match_empty"))? {
                Some(match_empty) => match_empty.is_truthy()?,
                None => true,
            };
            let clean = kwargs.copy()?;
            for key in [intern!(py, "__signature"), intern!(py, "__strict"), intern!(py, "__match_empty")] {
                if clean.contains(key)? {
                    clean.del_item(key)?;
                }
            }
            return evaluate_core(&c, &v, signature.as_ref(), strict, match_empty, &clean);
        }
    }
    evaluate_core(&c, &v, None, false, true, &kwargs_or_empty(py, kwargs))
}

/// evaluate_strict(__func_or_value, *, __signature=None, __match_empty=True, **kwargs)
fn evaluate_strict<'py>(py: Python<'py>, args: &Bound<'py, PyTuple>, kwargs: Option<&Bound<'py, PyDict>>) -> PyResult<Any<'py>> {
    let c = context(py)?;
    if args.len() != 1 {
        return evaluate_functions(py)?.evaluate_strict.bind(py).call(args, kwargs);
    }
    let v = args.get_item(0)?;
    if !is_callable_core(&c, &v)? {
        return Ok(v);
    }
    if let Some(kwargs) = kwargs {
        if has_special_keys(kwargs)? {
            return evaluate_functions(py)?.evaluate_strict.bind(py).call(args, Some(kwargs));
        }
    }
    evaluate_core(&c, &v, None, true, true, &kwargs_or_empty(py, kwargs))
}

fn evaluate_member_core<'py>(c: &Context, obj: &Any<'py>, key: &Any<'py>, signature: Option<&Any<'py>>, kwargs: &Bound<'py, PyDict>) -> PyResult<()> {
    let key = key.cast::<PyString>()?;
    let value = obj.getattr(key)?;
    let new = evaluate_core(c, &value, signature, true, true, kwargs)?;
    if !new.is(&value) {
        obj.setattr(key, &new)?;
    }
    Ok(())
}

/// evaluate_member(__obj, __key, __strict=True, **kwargs)
fn evaluate_member<'py>(py: Python<'py>, args: &Bound<'py, PyTuple>, kwargs: Option<&Bound<'py, PyDict>>) -> PyResult<Any<'py>> {
    let c = context(py)?;
    let special = match kwargs {
        Some(kwargs) => has_special_keys(kwargs)?,
        None => false,
    };
    if args.len() != 2 || special {
        return evaluate_functions(py)?.evaluate_member.bind(py).call(args, kwargs);
    }
    evaluate_member_core(&c, &args.get_item(0)?, &args.get_item(1)?, None, &kwargs_or_empty(py, kwargs))?;
    Ok(py.None().into_bound(py))
}

/// evaluate_members(obj, **kwargs)
fn evaluate_members<'py>(py: Python<'py>, args: &Bound<'py, PyTuple>, kwargs: Option<&Bound<'py, PyDict>>) -> PyResult<Any<'py>> {
    let c = context(py)?;
    let special = match kwargs {
        Some(kwargs) => has_special_keys(kwargs)?,
        None => false,
    };
    if args.len() != 1 || special {
        return evaluate_functions(py)?.evaluate_members.bind(py).call(args, kwargs);
    }
    let obj = args.get_item(0)?;
    let dynamic = obj.getattr(intern!(py, "_refinables_dynamic"))?;
    let dynamic = match dynamic.cast::<PyDict>() {
        Ok(dynamic) => dynamic,
        Err(_) => return evaluate_functions(py)?.evaluate_members.bind(py).call(args, kwargs),
    };
    if !dynamic.is_empty() {
        let kwargs = kwargs_or_empty(py, kwargs);
        // The same for all the members, so it's built once
        let signature = signature_from_kwargs_core(&kwargs)?;
        for key in dynamic.keys().iter() {
            evaluate_member_core(&c, &obj, &key, Some(&signature), &kwargs)?;
        }
    }
    Ok(py.None().into_bound(py))
}

/// dict(type(d).items(d))
fn dict_from_items<'py>(d: &Any<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = d.py();
    let result = PyDict::new(py);
    for item in dict_view(d, intern!(py, "items"), |b| &b.dict_items)?.try_iter()? {
        let item = item?;
        result.set_item(item.get_item(0)?, item.get_item(1)?)?;
    }
    Ok(result)
}

fn as_needed<'py>(c: &Context, d: &Bound<'py, PyDict>, kwargs: &Bound<'py, PyDict>, ignore: Option<&Any<'py>>, recursive: bool, depth: usize) -> PyResult<Any<'py>> {
    check_depth(depth)?;
    let py = d.py();
    let tp = d.get_type();
    let is_dict = tp.is(&c.b.dict_type);
    // A dict has no attributes
    let static_items = if is_dict { None } else { d.getattr_opt(intern!(py, "_static_items"))? };
    // Start from a copy and replace what evaluates to something else. A callback can change d, and that
    // must not happen while we are iterating over it. Subclasses can also override items(): MemberBinder
    // does that to bind lazily.
    let result = if is_dict || tp.is(&c.ns.namespace) { d.copy()? } else { dict_from_items(d)? };
    let mut ignored = Vec::new();
    for (k, v) in result.iter() {
        if let Some(ignore) = ignore {
            if ignore.contains(&k)? {
                ignored.push(k);
                continue;
            }
        }
        if let Some(static_items) = &static_items {
            if static_items.contains(&k)? {
                continue;
            }
        }
        let value = if recursive && is_namespace(c, &v)? {
            as_needed(c, v.cast::<PyDict>()?, kwargs, ignore, true, depth + 1)?
        } else {
            evaluate_core(c, &v, None, true, true, kwargs)?
        };
        if !value.is(&v) {
            // Replacing the value of a key that exists is fine during iteration
            result.set_item(&k, &value)?;
        }
    }
    for k in ignored {
        result.del_item(k)?;
    }
    if recursive {
        Ok(ns_from(c, py, &[result.as_any()], depth)?.into_any())
    } else {
        Ok(result.into_any())
    }
}

fn as_needed_entry<'py>(py: Python<'py>, d: &Any<'py>, kwargs: &Any<'py>, ignore: Option<&Any<'py>>, recursive: bool) -> PyResult<Any<'py>> {
    let c = context(py)?;
    if let (Ok(d), Ok(kwargs)) = (d.cast::<PyDict>(), kwargs.cast::<PyDict>()) {
        if is_plain_dict(c.b, kwargs) && !has_special_keys(kwargs)? {
            let ignore = match ignore {
                Some(ignore) => match ignore.cast::<PyTuple>() {
                    Ok(t) if t.is_empty() => None,
                    _ => Some(ignore),
                },
                None => None,
            };
            return as_needed(&c, d, kwargs, ignore, recursive, 0);
        }
    }
    let e = evaluate_functions(py)?;
    let python = if recursive { &e.evaluate_as_needed_recursively } else { &e.evaluate_as_needed };
    match ignore {
        Some(ignore) => python.bind(py).call1((d, kwargs, ignore)),
        None => python.bind(py).call1((d, kwargs)),
    }
}

/// evaluate_as_needed(d, kwargs, ignore=())
#[pyfunction]
#[pyo3(signature = (d, kwargs, ignore=None))]
fn evaluate_as_needed<'py>(py: Python<'py>, d: &Any<'py>, kwargs: &Any<'py>, ignore: Option<&Any<'py>>) -> PyResult<Any<'py>> {
    as_needed_entry(py, d, kwargs, ignore, false)
}

/// evaluate_as_needed_recursively(d, kwargs, ignore=())
#[pyfunction]
#[pyo3(signature = (d, kwargs, ignore=None))]
fn evaluate_as_needed_recursively<'py>(py: Python<'py>, d: &Any<'py>, kwargs: &Any<'py>, ignore: Option<&Any<'py>>) -> PyResult<Any<'py>> {
    as_needed_entry(py, d, kwargs, ignore, true)
}

/// is_callable(v)
#[pyfunction]
fn is_callable(py: Python<'_>, v: &Any<'_>) -> PyResult<bool> {
    is_callable_core(&context(py)?, v)
}

/// signature_from_kwargs(kwargs)
#[pyfunction]
fn signature_from_kwargs<'py>(kwargs: &Any<'py>) -> PyResult<Any<'py>> {
    let py = kwargs.py();
    match kwargs.cast::<PyDict>() {
        Ok(d) if is_plain_dict(builtins(py)?, kwargs) => signature_from_kwargs_core(d),
        _ => {
            // ','.join(sorted(keys(kwargs)))
            let keys = PyList::empty(py);
            for key in dict_view(kwargs, intern!(py, "keys"), |b| &b.dict_keys)?.try_iter()? {
                keys.append(key?)?;
            }
            keys.sort()?;
            intern!(py, ",").call_method1(intern!(py, "join"), (keys,))
        }
    }
}

/// get_signature(func)
#[pyfunction]
fn get_signature<'py>(py: Python<'py>, func: &Any<'py>) -> PyResult<Any<'py>> {
    get_signature_core(&context(py)?, func)
}

// --- The module --------------------------------------------------------------------------------

/// A function that gets the args tuple and the kwargs dict of the call as they are. A #[pyfunction] with
/// **kwargs gets a new dict that PyO3 fills with one item at a time, which costs more than the rest of
/// the call for the functions that take the evaluate parameters as keyword arguments.
macro_rules! with_kwargs {
    ($m:expr, $name:literal, $cname:expr, $f:ident) => {
        $m.add(
            $name,
            PyCFunction::new_closure(
                $m.py(),
                Some($cname),
                None,
                |args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>| -> PyResult<Py<PyAny>> { Ok($f(args.py(), args, kwargs)?.unbind()) },
            )?,
        )?;
    };
}

#[pymodule]
fn _rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(init_struct, m)?)?;
    m.add_function(wrap_pyfunction!(init_namespace, m)?)?;
    m.add_function(wrap_pyfunction!(init_evaluate, m)?)?;

    with_kwargs!(m, "setdefaults_path", c"setdefaults_path", setdefaults_path);
    m.add_function(wrap_pyfunction!(flatten_items, m)?)?;

    with_kwargs!(m, "merged", c"merged", merged);
    m.add_function(wrap_pyfunction!(items, m)?)?;
    m.add_function(wrap_pyfunction!(keys, m)?)?;
    m.add_function(wrap_pyfunction!(values, m)?)?;

    with_kwargs!(m, "evaluate", c"evaluate", evaluate);
    with_kwargs!(m, "evaluate_strict", c"evaluate_strict", evaluate_strict);
    with_kwargs!(m, "evaluate_member", c"evaluate_member", evaluate_member);
    with_kwargs!(m, "evaluate_members", c"evaluate_members", evaluate_members);
    m.add_function(wrap_pyfunction!(evaluate_as_needed, m)?)?;
    m.add_function(wrap_pyfunction!(evaluate_as_needed_recursively, m)?)?;
    m.add_function(wrap_pyfunction!(is_callable, m)?)?;
    m.add_function(wrap_pyfunction!(signature_from_kwargs, m)?)?;
    m.add_function(wrap_pyfunction!(get_signature, m)?)?;
    Ok(())
}
