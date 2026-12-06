using App.Features;

namespace App.Tests;

public class {{name}}Tests
{
    [Fact]
    public void IsReady() => Assert.True({{name}}Feature.Describe().Ready);
}
