from aegisflow.context.symbols import extract_symbols


def test_exports_and_comments():
    text = """// export const fake = 1
export default function Hello() {}
export { a as b, default as Thing } from "./x"
export * as ns from "./x"
export type { T }
export abstract class Abstract {}
export declare const declared: string
export default () => 1
"""
    assert set(extract_symbols("x.ts", text)) == {
        "Hello",
        "b",
        "Thing",
        "ns",
        "T",
        "Abstract",
        "declared",
        "default",
    }


def test_python_invalid():
    assert extract_symbols("x.py", "def invalid(") == ()


def test_multiline_string_does_not_create_exports():
    text = "const template = `\nexport const Bogus = 1\n`;\nexport const Real = 1"
    assert extract_symbols("x.ts", text) == ("Real",)


def test_multiline_export_block_and_deep_nesting():
    assert extract_symbols("x.ts", "export {\n  a,\n  b as c, // d\n}\n") == ("a", "c")
    assert extract_symbols("x.py", "x = " + "(" * 5000 + ")" * 5000) == ()
