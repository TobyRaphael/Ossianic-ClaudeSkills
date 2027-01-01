use crate::store::{self, Store};
use std::sync::Arc;

macro_rules! log_op {
    ($e:expr) => {
        println!("{}", $e)
    };
}

pub struct Engine {
    store: Box<dyn Store>,
    name: Arc<String>,
}

impl Engine {
    pub fn new(store: Box<dyn Store>) -> Self {
        Engine { store, name: Arc::new(String::new()) }
    }

    pub async fn update(&mut self, key: &str, value: String) {
        log_op!(key);
        let key = store::normalise(key);
        self.store.persist(key, value);
    }
}
