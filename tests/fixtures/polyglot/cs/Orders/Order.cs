using System.Collections.Generic;

namespace Shop.Orders
{
    public enum OrderStatus { Open, Submitted }

    public record OrderLine(string Sku, decimal Price, int Quantity);

    public class Order
    {
        private readonly List<OrderLine> _lines = new();

        public int Id { get; init; }
        public OrderStatus Status { get; private set; } = OrderStatus.Open;
        public decimal Total => PriceCalculator.Sum(_lines);

        public void AddLine(OrderLine line) => _lines.Add(line);

        public void MarkSubmitted()
        {
            // A brace in a comment } and a string must not confuse the parser.
            var note = $"order {{literal}} {Describe(Id)} done }}";
            Status = OrderStatus.Submitted;
        }

        private static string Describe(int id) => $@"#{id} ""quoted""";
    }

    public static class PriceCalculator
    {
        public static decimal Sum(IEnumerable<OrderLine> lines)
        {
            decimal total = 0;
            foreach (var l in lines) total += l.Price * l.Quantity;
            return total;
        }
    }
}
