use kv_store::{Engine, MemoryStore};

#[tokio::test]
async fn updates() {
    let mut engine = Engine::new(Box::new(MemoryStore::with_seed("x")));
    engine.update("k", "v".into()).await;
}
