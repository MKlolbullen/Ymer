// {{app}}: the API's entry point.
using App.Data;
using App.Endpoints;

var builder = WebApplication.CreateBuilder(args);
builder.Services.AddProblemDetails();
builder.Services.AddSingleton(_ => new ItemStore(
    builder.Configuration.GetConnectionString("Default") ?? "Data Source=app.db"));

var app = builder.Build();
app.UseExceptionHandler();
app.Services.GetRequiredService<ItemStore>().CreateTables();

app.MapGet("/health", () => Results.Ok(new { status = "ok" }));
app.MapItemEndpoints();

app.Run();

public partial class Program;
