using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NavDeck.Core;

/// <summary>An error the host returned: HTTP status + its stable code + a message to show.</summary>
public sealed class HostApiException(int status, string code, string message) : Exception(message)
{
    public int Status { get; } = status;
    public string Code { get; } = code;
}

/// <summary>
/// Client for the host's loopback API (docs/host-api.md). JSON in and out as
/// <see cref="JsonNode"/>: the host owns the shapes; typed views live in <see cref="Snapshot"/>.
/// </summary>
public sealed class HostApi : IDisposable
{
    private readonly HttpClient _http;

    public HostApi(Uri baseUrl, string token, HttpMessageHandler? handler = null)
    {
        _http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: false);
        _http.BaseAddress = new Uri(baseUrl, "/v1/");
        _http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        _http.Timeout = TimeSpan.FromSeconds(75); // events long-poll up to 60 s
    }

    public Uri BaseUrl => _http.BaseAddress!;

    public async Task<JsonNode?> SendAsync(HttpMethod method, string path, object? body = null,
                                           CancellationToken ct = default)
    {
        using var req = new HttpRequestMessage(method, path);
        if (body is not null)
        {
            var json = body as string ?? JsonSerializer.Serialize(body, body.GetType());
            req.Content = new StringContent(json, Encoding.UTF8, "application/json");
        }
        else if (method == HttpMethod.Post || method == HttpMethod.Put)
        {
            req.Content = new StringContent("{}", Encoding.UTF8, "application/json");
        }
        using var res = await _http.SendAsync(req, ct).ConfigureAwait(false);
        var text = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
        JsonNode? node = null;
        if (!string.IsNullOrEmpty(text) &&
            res.Content.Headers.ContentType?.MediaType == "application/json")
        {
            node = JsonNode.Parse(text);
        }
        if (!res.IsSuccessStatusCode)
        {
            var err = node?["error"];
            throw new HostApiException((int)res.StatusCode,
                err?["code"]?.GetValue<string>() ?? "http",
                err?["message"]?.GetValue<string>() ?? $"HTTP {(int)res.StatusCode}");
        }
        return node;
    }

    public Task<JsonNode?> GetAsync(string path, CancellationToken ct = default) =>
        SendAsync(HttpMethod.Get, path, null, ct);

    public Task<JsonNode?> PostAsync(string path, object? body = null, CancellationToken ct = default) =>
        SendAsync(HttpMethod.Post, path, body ?? new { }, ct);

    public Task<JsonNode?> PutAsync(string path, object body, CancellationToken ct = default) =>
        SendAsync(HttpMethod.Put, path, body, ct);

    public Task<JsonNode?> DeleteAsync(string path, CancellationToken ct = default) =>
        SendAsync(HttpMethod.Delete, path, null, ct);

    public async Task<byte[]> GetBytesAsync(string path, CancellationToken ct = default)
    {
        using var res = await _http.GetAsync(path, ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
            throw new HostApiException((int)res.StatusCode, "http", $"HTTP {(int)res.StatusCode}");
        return await res.Content.ReadAsByteArrayAsync(ct).ConfigureAwait(false);
    }

    /// <summary>POST JSON, get bytes back (POST render → PNG).</summary>
    public async Task<byte[]> PostBytesAsync(string path, object body, CancellationToken ct = default)
    {
        using var req = new HttpRequestMessage(HttpMethod.Post, path)
        {
            Content = new StringContent(JsonSerializer.Serialize(body, body.GetType()), Encoding.UTF8, "application/json"),
        };
        using var res = await _http.SendAsync(req, ct).ConfigureAwait(false);
        if (!res.IsSuccessStatusCode)
        {
            var text = await res.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            var err = text.StartsWith('{') ? JsonNode.Parse(text)?["error"] : null;
            throw new HostApiException((int)res.StatusCode, err?["code"]?.GetValue<string>() ?? "http",
                err?["message"]?.GetValue<string>() ?? $"HTTP {(int)res.StatusCode}");
        }
        return await res.Content.ReadAsByteArrayAsync(ct).ConfigureAwait(false);
    }

    public async Task<Snapshot> StatusAsync(CancellationToken ct = default) =>
        Snapshot.From(await GetAsync("status", ct).ConfigureAwait(false));

    /// <summary>Long-poll <c>GET events</c>; returns the events and the new cursor.</summary>
    public async Task<(IReadOnlyList<JsonObject> Events, long Last)> EventsAsync(
        long after, double waitSeconds, CancellationToken ct = default)
    {
        var node = await GetAsync(string.Create(System.Globalization.CultureInfo.InvariantCulture,
            $"events?after={after}&wait={waitSeconds:0.#}"), ct).ConfigureAwait(false);
        var list = node?["events"]?.AsArray().OfType<JsonObject>().ToList() ?? [];
        return (list, node?["last"]?.GetValue<long>() ?? after);
    }

    public void Dispose() => _http.Dispose();
}
