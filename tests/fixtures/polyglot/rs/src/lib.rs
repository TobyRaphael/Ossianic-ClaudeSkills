//! Tiny key-value store.
pub mod engine;
pub mod store;

pub use crate::engine::Engine;
pub use store::{memory::MemoryStore, Store};
