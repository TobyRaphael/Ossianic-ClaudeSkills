using System.Threading.Tasks;

namespace Shop.Orders;

public class SqlOrderRepository : IOrderRepository
{
    public async Task<Order?> FindAsync(int id)
    {
        const string sql = """
            SELECT * FROM "orders" WHERE id = { id }
            """;
        return await Task.FromResult<Order?>(null);
    }

    public Task SaveAsync(Order order)
    {
#if NET8_0
        if (order.Id > 0) {
#else
        if (order.Id > 1) {
#endif
            Audit("saved");
        }
        return Task.CompletedTask;
    }

    private void Audit(string what) { }
}

public class MemoryOrderRepository : IOrderRepository
{
    public Task<Order?> FindAsync(int id) => Task.FromResult<Order?>(new Order());
    public Task SaveAsync(Order order) => Task.CompletedTask;
}
