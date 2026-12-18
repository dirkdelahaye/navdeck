using NavDeck.Core;

namespace NavDeck.Core.Tests;

/// <summary>
/// Starts the real <c>python -m navdeck_host</c> from this checkout in attach mode, with
/// %LOCALAPPDATA% and %APPDATA% pointed at a temp folder (so it never sees the PC's real
/// status.json, settings or logs, and never starts a bridge), then talks to it.
/// </summary>
public class HostIntegrationTests
{
    [Fact]
    public async Task StartsTalksAndStops()
    {
        var loc = HostLauncher.Locate(AppContext.BaseDirectory, out var problem);
        if (loc is null)
        {
            Assert.Equal("app_host_no_python", problem); // no Python here: nothing to run
            return;
        }
        var tmp = Directory.CreateTempSubdirectory("navdeck-it-");
        try
        {
            var env = new Dictionary<string, string>
            {
                ["LOCALAPPDATA"] = Path.Combine(tmp.FullName, "local"),
                ["APPDATA"] = Path.Combine(tmp.FullName, "roaming"),
            };
            using var launcher = new HostLauncher(loc, env, "--mode", "attach");
            var running = new TaskCompletionSource<HostState>(TaskCreationOptions.RunContinuationsAsynchronously);
            launcher.StateChanged += s =>
            {
                if (s.Phase == HostPhase.Running) running.TrySetResult(s);
            };
            launcher.Start();
            var done = await Task.WhenAny(running.Task, Task.Delay(TimeSpan.FromSeconds(60)));
            Assert.True(done == running.Task, $"host did not start: {launcher.LastError}");
            var st = running.Task.Result;
            Assert.True(st.Url!.IsLoopback);

            using var api = new HostApi(st.Url, st.Token!);
            var health = await api.GetAsync("health");
            Assert.Equal("attach", health!["mode"]!.GetValue<string>());
            var snap = await api.StatusAsync();
            Assert.Equal("red", snap.State); // no status.json in the temp profile

            using var wrong = new HostApi(st.Url, "x" + st.Token);
            var e = await Assert.ThrowsAsync<HostApiException>(() => wrong.GetAsync("health"));
            Assert.Equal(401, e.Status);

            Assert.True(File.Exists(Path.Combine(tmp.FullName, "local", "NavDeck", "api.json")));
            launcher.Stop();
            await Task.Delay(500);
            await Assert.ThrowsAnyAsync<HttpRequestException>(() => api.GetAsync("health"));
        }
        finally
        {
            for (var i = 0; i < 10; i++)
            {
                try { tmp.Delete(true); break; } catch (IOException) { await Task.Delay(300); }
            }
        }
    }
}
