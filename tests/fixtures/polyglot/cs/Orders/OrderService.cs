using System;
using System.Threading.Tasks;

namespace Shop.Orders;

public class OrderService(IOrderRepository repository)
{
    private readonly IOrderRepository _repository = repository;

    public async Task<bool> SubmitAsync(int id)
    {
        var order = await _repository.FindAsync(id);
        if (order is null) return false;
        order.MarkSubmitted();
        await _repository.SaveAsync(order);
        return true;
    }

    public (int count, string label) Summarise<T>(T input) where T : class
    {
        return (1, "x".Shout());
    }
}

public static class StringExtensions
{
    public static string Shout(this string s) => s.ToUpperInvariant();
}
