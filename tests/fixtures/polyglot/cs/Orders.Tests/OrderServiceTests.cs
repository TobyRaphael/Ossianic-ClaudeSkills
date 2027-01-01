using Shop.Orders;
using Xunit;

namespace Shop.Orders.Tests;

public class OrderServiceTests
{
    [Fact]
    public async Task Submit_marks_order()
    {
        var service = new OrderService(new MemoryOrderRepository());
        Assert.False(await service.SubmitAsync(1));
    }

    [Theory]
    [InlineData(2)]
    public void Totals(int qty)
    {
        var order = new Order();
        order.AddLine(new OrderLine("a", 1m, qty));
        Assert.Equal(qty, order.Total);
    }
}
