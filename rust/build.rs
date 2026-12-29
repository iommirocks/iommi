fn main() {
    // An extension module doesn't link to libpython, the symbols are resolved when it is imported
    pyo3_build_config::add_extension_module_link_args();
}
