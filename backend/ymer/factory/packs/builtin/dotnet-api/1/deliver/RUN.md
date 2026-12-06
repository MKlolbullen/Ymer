Needs the .NET 10 SDK.

```sh
dotnet test                          # the tests
dotnet run --project src/App         # serves the API (the address is printed)
dotnet publish src/App -c Release    # a build to deploy, in src/App/bin/Release/
```

The data is in `app.db` (SQLite) unless `ConnectionStrings__Default` says otherwise. As a
container: `docker build -t app . && docker run --rm -p 8080:8080 -v app-data:/data app`.
