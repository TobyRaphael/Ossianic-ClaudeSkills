use std::collections::HashMap;

use super::{normalise, Store};

#[derive(Default, Debug)]
pub struct MemoryStore {
    items: HashMap<String, String>,
}

impl MemoryStore {
    pub fn with_seed(key: &str) -> Self {
        let mut store = MemoryStore::default();
        store.persist(key, String::from(r#"a "raw" } string"#));
        store
    }
}

impl Store for MemoryStore {
    fn read(&self, key: &str) -> Option<String> {
        self.items.get(normalise(key)).cloned()
    }

    fn persist(&mut self, key: &str, value: String) {
        self.items.insert(normalise(key).to_string(), value);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seeds() {
        let store = MemoryStore::with_seed("a");
        assert!(store.read("a").is_some());
    }
}
