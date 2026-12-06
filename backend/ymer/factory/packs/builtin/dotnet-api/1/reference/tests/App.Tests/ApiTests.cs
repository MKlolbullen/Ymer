using System.Net;
using System.Net.Http.Json;
using App.Data;
using Microsoft.AspNetCore.Mvc.Testing;

namespace App.Tests;

/// <summary>Starts the whole API in memory, with its own SQLite file.</summary>
public class ApiTests : IDisposable
{
    private readonly string _db = Path.Combine(Path.GetTempPath(), $"app-test-{Guid.NewGuid():N}.db");
    private readonly WebApplicationFactory<Program> _factory;

    public ApiTests()
    {
        _factory = new WebApplicationFactory<Program>().WithWebHostBuilder(host =>
            host.UseSetting("ConnectionStrings:Default", $"Data Source={_db};Pooling=False"));
    }

    public void Dispose()
    {
        _factory.Dispose();
        File.Delete(_db);
        GC.SuppressFinalize(this);
    }

    [Fact]
    public async Task HealthSaysOk()
    {
        var health = await _factory.CreateClient().GetFromJsonAsync<Dictionary<string, string>>("/health");
        Assert.Equal("ok", health!["status"]);
    }

    [Fact]
    public async Task AddedItemsCanBeRead()
    {
        var client = _factory.CreateClient();
        var created = await client.PostAsJsonAsync("/items", new { name = " First " });
        Assert.Equal(HttpStatusCode.Created, created.StatusCode);
        var item = await created.Content.ReadFromJsonAsync<Item>();
        Assert.Equal("First", item!.Name);

        var again = await client.GetFromJsonAsync<Item>($"/items/{item.Id}");
        Assert.Equal(item, again);
        Assert.Equal(HttpStatusCode.NotFound, (await client.GetAsync("/items/999")).StatusCode);
    }

    [Fact]
    public async Task AnItemNeedsAName()
    {
        var response = await _factory.CreateClient().PostAsJsonAsync("/items", new { name = "" });
        Assert.Equal(HttpStatusCode.BadRequest, response.StatusCode);
    }
}
