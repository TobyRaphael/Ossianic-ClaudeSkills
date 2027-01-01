pub mod memory;

/// Lifetimes ('a) and chars ('{') must not confuse the lexer.
pub trait Store {
    fn read(&self, key: &str) -> Option<String>;
    fn persist(&mut self, key: &str, value: String);
    fn has(&self, key: &str) -> bool {
        self.read(key).is_some()
    }
}

pub fn normalise<'a>(key: &'a str) -> &'a str {
    let _open = '{';
    key.trim_matches(|c: char| c == '\'' || c == '}')
}
