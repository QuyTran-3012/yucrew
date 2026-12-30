from aegisflow.design.hardcoded import hardcoded_values


def test_added_colours_and_exclusions():
    patch = b"""diff --git a/tokens.css b/tokens.css
--- a/tokens.css
+++ b/tokens.css
@@ -1 +1 @@
-old
+:root { color: #abc; }
diff --git "a/my file.css" "b/my file.css"
--- "a/my file.css"
+++ "b/my file.css"
@@ -2,2 +2,5 @@
-old: #123;
 context
+/* #fff */
+<a href="#abc">x</a>
+color: rgb(1, 2, 3);
+background: #abcdef;
"""
    values = hardcoded_values(patch, {"tokens.css"})
    assert [(v.file, v.line, v.value) for v in values] == [
        ("my file.css", 5, "rgb(1, 2, 3)"),
        ("my file.css", 6, "#abcdef"),
    ]


def test_hunk_headers_and_non_newline_characters():
    patch = (
        "+++ b/app.css\n@@ -1,2 +1,4 @@\n-old\n+++ b/tokens.css\n"
        "+a\f\v\u0085\u2028\rb { color: #fff }\n"
        "\\ No newline at end of file\n+color: #abc\n context\n"
        "+++ b/next.css\n@@ -1 +1 @@\n-old\n+color: #def\n"
    ).encode()
    assert [(v.file, v.line, v.value) for v in hardcoded_values(patch, {"tokens.css"})] == [
        ("app.css", 2, "#fff"),
        ("app.css", 3, "#abc"),
        ("next.css", 1, "#def"),
    ]


def test_quoted_utf8_path():
    patch = b'+++ "b/th\\341\\272\\273.css"\n@@ -0,0 +1 @@\n+color: #fff\n'
    assert hardcoded_values(patch, ())[0].file == "thẻ.css"


def test_comments_selectors_and_url_fragments():
    patch = b"""+++ b/app.css
@@ -0,0 +1,13 @@
+/* open
+ * like #fff
+ */
+* { color: #fff }
+/* x */ color: #abc
+a{b:url(/x.png);color:#def}
+/docs#abc
+href="/a/b#fff"
+#fab {
+#add:hover {
+div #fab,
+x{color:#fab}
+<!-- x --> color: #123
"""
    assert [(v.line, v.value) for v in hardcoded_values(patch, ())] == [
        (4, "#fff"),
        (5, "#abc"),
        (6, "#def"),
        (12, "#fab"),
        (13, "#123"),
    ]


def test_comment_marks_in_strings_and_wrapped_values_hide_nothing():
    script = b"""+++ b/app.ts
@@ -0,0 +1,3 @@
+const a = "/*"; const c = "#fff"
+const d = '#eee'
+const e = `<!--`; const f = "#ddd"
"""
    assert [v.value for v in hardcoded_values(script, ())] == ["#fff", "#eee", "#ddd"]
    style = b"""+++ b/app.css
@@ -1,2 +1,9 @@
 a { color: red; }
+#fab,
+b { background: linear-gradient(
+  #fff,
+  #000 50%
+); mask:
+  #abc,
+  #def; }
 c { color: red; }
"""
    assert [v.value for v in hardcoded_values(style, ())] == ["#fff", "#000", "#abc", "#def"]


def test_defining_a_css_variable_is_a_token_but_using_a_colour_is_not():
    style = b"""+++ b/src/app/styles.css
@@ -0,0 +1,6 @@
+:root { --line: #c9ced8; --shadow: 0 1px rgb(0, 0, 0);
+  --danger: #9b1c1c;
+}
+a { color: #111; --ok: #222; border-color: #333; }
+b { color: var(--line, #444); }
+const { }
"""
    assert [v.value for v in hardcoded_values(style, ())] == ["#111", "#333", "#444"]
    script = b"""+++ b/a.tsx
@@ -0,0 +1 @@
+const style = "--line: #555";
"""
    assert [v.value for v in hardcoded_values(script, ())] == ["#555"]
