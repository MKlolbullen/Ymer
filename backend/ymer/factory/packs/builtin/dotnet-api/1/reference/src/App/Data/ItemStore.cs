using Microsoft.Data.Sqlite;

namespace App.Data;

/// <summary>One record of the app. Replace it with the app's own records.</summary>
public record Item(long Id, string Name);

/// <summary>Items in SQLite. Every method opens its own connection, so it is safe to
/// share between requests.</summary>
public class ItemStore(string connectionString)
{
    private SqliteConnection Open()
    {
        var connection = new SqliteConnection(connectionString);
        connection.Open();
        return connection;
    }

    public void CreateTables()
    {
        using var connection = Open();
        using var command = connection.CreateCommand();
        command.CommandText =
            "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)";
        command.ExecuteNonQuery();
    }

    public Item Add(string name)
    {
        using var connection = Open();
        using var command = connection.CreateCommand();
        command.CommandText = "INSERT INTO items (name) VALUES ($name) RETURNING id";
        command.Parameters.AddWithValue("$name", name);
        var id = (long)command.ExecuteScalar()!;
        return new Item(id, name);
    }

    public Item? Get(long id)
    {
        using var connection = Open();
        using var command = connection.CreateCommand();
        command.CommandText = "SELECT id, name FROM items WHERE id = $id";
        command.Parameters.AddWithValue("$id", id);
        using var reader = command.ExecuteReader();
        return reader.Read() ? new Item(reader.GetInt64(0), reader.GetString(1)) : null;
    }

    public List<Item> List()
    {
        using var connection = Open();
        using var command = connection.CreateCommand();
        command.CommandText = "SELECT id, name FROM items ORDER BY id";
        using var reader = command.ExecuteReader();
        var items = new List<Item>();
        while (reader.Read())
        {
            items.Add(new Item(reader.GetInt64(0), reader.GetString(1)));
        }
        return items;
    }
}
