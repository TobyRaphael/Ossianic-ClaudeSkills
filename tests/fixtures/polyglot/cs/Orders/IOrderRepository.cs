using System.Threading.Tasks;

namespace Shop.Orders;

public interface IOrderRepository
{
    Task<Order?> FindAsync(int id);
    Task SaveAsync(Order order);
}
