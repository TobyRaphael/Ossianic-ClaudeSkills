# The relationship graph

Nodes are files, types, functions, methods, properties, constants and tests. An edge from A to B means A depends on B, so a
change to B can reach A. Python is parsed with the standard `ast` module. C#, Rust and TypeScript/JavaScript use tolerant
parsers written for this skill. There is nothing to install, and code that does not compile still works.

## Edges

| Kind | Example |
|---|---|
| call, new | calling a function, constructing a type |
| attr, name | reading a property, passing a function as a value |
| type | a type in a signature, field or generic argument |
| inherits, implements | a base type; a member that fulfils or overrides another |
| dispatch | an interface member to each implementation, since a call through it may land there |
| macro, import | using a `macro_rules!` macro; importing a file (followed only when the whole file changed) |

Receivers are resolved from declared types, fields, constructor calls and declared return types. When that fails, a method name
found in at most three places becomes a "possible" edge, and common names such as `get` or `Add` are dropped. `stats` counts the
drops as `ambiguous_dropped`.

## By language

**C#**: namespaces, file-scoped namespaces, global and aliased usings, partial classes, records, primary constructors, extension
methods, top-level statements. The first branch of an `#if` is read, and later ones where their braces balance. Lambdas and local
functions belong to the method that contains them. Overloads share one node. Not seen: types registered by assembly scanning,
source generators, XAML and Razor.

**Rust**: modules across files, `use` trees and re-exports, workspace crates by name, `impl` blocks wherever they are, trait
implementations and default methods. Not seen: code produced by macros, derives, blanket implementations. `cfg` is ignored, so
all platforms are included.

**TypeScript and JavaScript**: ES imports and re-exports, simple `require`, `paths` and `baseUrl` from tsconfig, workspace packages
by name, JSX components, arrow functions, class fields, wrappers such as `memo(...)`. `describe` and `it` blocks are nodes, so
impact is reported per test. Not seen: structural typing without `implements`, `extends` in tsconfig, Vue and Svelte files.

**Python**: packages, relative imports, re-exports through `__init__`, annotations, `self.x` assignments, properties. A file using
syntax newer than the interpreter running the script is read by indentation instead, with less detail, and `stats` names it.
Running the script with a newer Python avoids that. Not seen: monkey-patching, `getattr`, pytest fixtures injected by name.

## Tests

A symbol is a test by location (`tests/`, `*.test.ts`, `test_*.py`, `*Tests.cs`) or by marker (`[Fact]`, `#[test]`, `test_`). "Not
reached by any test" means no path in this graph. An end-to-end test over HTTP, for instance, will not show.

## Adding a language

Write an extractor that returns a `FileInfo` (see `scripts/acx/model.py`), register its extensions in `LANG_BY_EXT`, teach
`Resolver.module_file` how its imports map to files, and raise `EXTRACTOR_VERSION` so that caches are rebuilt.
