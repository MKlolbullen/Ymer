using App.Data;

namespace App.Endpoints;

public record NewItem(string? Name);

public static class ItemEndpoints
{
    public static void MapItemEndpoints(this IEndpointRouteBuilder app)
    {
        var items = app.MapGroup("/items");

        items.MapGet("/", (ItemStore store) => Results.Ok(store.List()));

        items.MapGet("/{id:long}", (long id, ItemStore store) =>
            store.Get(id) is { } item ? Results.Ok(item) : Results.NotFound());

        items.MapPost("/", (NewItem input, ItemStore store) =>
        {
            var name = input.Name?.Trim() ?? "";
            if (name.Length == 0)
            {
                return Results.ValidationProblem(new Dictionary<string, string[]>
                {
                    ["name"] = ["A name is required."],
                });
            }
            var item = store.Add(name);
            return Results.Created($"/items/{item.Id}", item);
        });
    }
}
