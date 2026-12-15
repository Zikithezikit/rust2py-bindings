from rust2py_bindings import text


def test_text_cannot_escape_its_quotes() -> None:
    nasty = 'a"b\\c\n"""d\0\x1b[31m\u202e\\'
    literal = text.rust_string(nasty)
    assert literal == ('"a\\"b\\\\c\\u{a}\\"\\"\\"d\\u{0}\\u{1b}[31m\\u{202e}\\\\"')
    source = "\n".join(text.docstring(nasty))
    value = eval(source)  # Our own output, and the point of the test.
    assert value == 'a"b\\c\n"""d[31m\\\n'


def test_docs_lose_what_is_only_for_rust() -> None:
    docs = "Use [`Foo`](x::Foo) or [`Bar`].\n\n# Examples\n\n```\nlet a;\n```\n\nEnd.\n"
    assert text.clean_docs(docs) == "Use `Foo` or `Bar`.\n\nEnd."
