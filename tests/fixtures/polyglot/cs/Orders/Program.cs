using Shop.Orders;

var builder = WebApplication.CreateBuilder(args);
builder.Services.AddScoped<IOrderRepository, SqlOrderRepository>();
var app = builder.Build();
app.MapPost("/orders/{id}/submit", (int id, OrderService svc) => svc.SubmitAsync(id));
app.Run();
