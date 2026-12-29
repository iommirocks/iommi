from tests.helpers import req

request = req('get')


def test_production_use():
    # language=rst
    """
    Production use
    --------------

    You probably want to define your own `Style` in a production scenario. See
    :doc:`How to create a Style <styles>`, and especially the section on how to integrate into
    an existing code base.

    Just like you have your own custom base class for Django's `Model` to have a
    central place to put customization you will want to do the same for the base
    classes of iommi. In iommi this is even more important since you will almost
    certainly want to add more shortcuts that are specific to your product.

    Copy this boilerplate to some place in your code and import these classes
    instead of the corresponding ones from iommi:


    """
    import iommi


    class Page(iommi.Page):
        pass


    class Action(iommi.Action):
        pass


    class Field(iommi.Field):
        pass


    class Form(iommi.Form):
        class Meta:
            member_class = Field
            page_class = Page
            action_class = Action


    class Filter(iommi.Filter):
        pass


    class Query(iommi.Query):
        class Meta:
            member_class = Filter
            form_class = Form


    class Column(iommi.Column):
        pass


    class Table(iommi.Table):
        class Meta:
            member_class = Column
            form_class = Form
            query_class = Query
            page_class = Page
            action_class = Action


    class EditColumn(iommi.EditColumn):
        pass


    class EditTable(iommi.EditTable):
        class Meta:
            member_class = EditColumn
            form_class = Form
            query_class = Query
            page_class = Page
            action_class = Action


    class Menu(iommi.Menu):
        pass


    class MenuItem(iommi.MenuItem):
        pass


    class PanelCol(iommi.PanelCol):
        pass


    class Panel(iommi.Panel):
        class Meta:
            col_class = PanelCol

    # language=rst
    """
    Admin
    ~~~~~
    
    If you are using the iommi admin you will want to tell it to use your custom classes too:
    """
    import iommi.admin

    class Admin(iommi.admin.Admin):
        class Meta:
            table_class = EditTable
            form_class = Form


def test_experimental_rust():
    # language=rst
    """
    Experimental: native extension
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

    iommi has native implementations, written in Rust, of some of its hottest
    functions: the evaluation of callbacks and the merging of namespaces. In
    iommi's own benchmarks requests are 8% to 29% faster with it, and the output
    is the same. It is experimental and off by default. Turn it on in your settings:

    .. code-block:: python

        IOMMI_EXPERIMENTAL_RUST = True

    Things to know:

    - The setting is read when iommi is imported, so it can't be changed after
      that. If your settings module imports iommi (to define `IOMMI_DEFAULT_STYLE`
      for example), put `IOMMI_EXPERIMENTAL_RUST` above that import. You get a
      warning at startup if the setting was seen too late.
    - The native extension is a part of the wheels for Linux (x86-64 and ARM64,
      glibc and musl), macOS (Apple silicon and Intel) and Windows (x86-64).
      On other platforms, and when iommi is built from source, you get a warning
      and the Python implementations are used.
    - With the extension the functions in `iommi.evaluate` are native, so a test
      that mocks one of them to see how iommi calls it will not see the calls.

    To build the extension in a checkout of iommi, run `make rust`. That needs
    a Rust toolchain.
    """
