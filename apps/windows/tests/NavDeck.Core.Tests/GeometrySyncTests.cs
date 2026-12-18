using System.Text.Json.Nodes;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

/// <summary>DeckGeometry (C#) against deckrender.Geometry (Python): constants and every probe
/// in deck_geometry.json (written by apps/windows/tools/deck_geometry.py; a Python test fails
/// when that file is out of date, so a change on either side fails a test).</summary>
public class GeometrySyncTests
{
    private static JsonNode Data() =>
        JsonNode.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "deck_geometry.json")))!;

    [Fact]
    public void ConstantsMatch()
    {
        var c = Data()["consts"]!;
        double D(string k) => c[k]!.GetValue<double>();
        Assert.Equal(D("KEY"), DeckGeometry.Key);
        Assert.Equal(D("GAP"), DeckGeometry.Gap);
        Assert.Equal(D("MARGIN"), DeckGeometry.Margin);
        Assert.Equal(D("LIGHT_STRIP"), DeckGeometry.LightStrip);
        Assert.Equal(D("LIGHT_H"), DeckGeometry.LightH);
        Assert.Equal(D("BANNER_HEIGHT"), DeckGeometry.BannerHeight);
        Assert.Equal(D("STRIP_ICON"), DeckGeometry.StripIcon);
        Assert.Equal(D("STRIP_ICON_STEP"), DeckGeometry.StripIconStep);
        Assert.Equal(D("STRIP_ICON_BOTTOM"), DeckGeometry.StripIconBottom);
        Assert.Equal(D("MIN_BRIGHT"), DeckGeometry.MinBright);
        Assert.Equal(D("DEFAULT_VOLUME"), DeckGeometry.DefaultVolume);
    }

    [Fact]
    public void EveryCaseAndProbeMatches()
    {
        foreach (var k in Data()["cases"]!.AsArray())
        {
            var scr = k!["screen"]!.AsArray();
            var g = new DeckGeometry(scr[0]!.GetValue<int>(), scr[1]!.GetValue<int>(),
                                     k["rows"]!.GetValue<int>(), k["cols"]!.GetValue<int>());
            Assert.Equal(k["scale"]!.GetValue<double>(), g.Scale, 6);
            Assert.Equal(k["grid_w"]!.GetValue<double>(), g.GridW, 6);
            Assert.Equal(k["grid_h"]!.GetValue<double>(), g.GridH, 6);
            Assert.Equal(k["light_cx"]!.GetValue<double>(), g.LightCx, 1e-5);
            Assert.Equal(k["light_top"]!.GetValue<double>(), g.LightTop, 1e-5);
            for (var i = 0; i < 2; i++)
                Assert.Equal(k["strip_icon_cy"]![i]!.GetValue<double>(), g.StripIconCy(i), 1e-5);
            var kb = g.KeyBox(g.Rows - 1, g.Cols - 1);
            var want = k["key_box_last"]!.AsArray().Select(v => v!.GetValue<double>()).ToArray();
            Assert.Equal(want, new[] { kb.L, kb.T, kb.R, kb.B }.Select(v => Math.Round(v, 6)).ToArray());
            var sf = g.StripFader();
            want = k["strip_fader"]!.AsArray().Select(v => v!.GetValue<double>()).ToArray();
            Assert.Equal(want, new[] { sf.L, sf.T, sf.R, sf.B }.Select(v => Math.Round(v, 6)).ToArray());
            foreach (var cc in k["confirm"]!.AsArray())
            {
                var v = cc!.AsArray().Select(x => x!.GetValue<int>()).ToArray();
                Assert.Equal((v[2], v[3], v[4], v[5]),
                    DeckGeometry.ConfirmCells(g.Rows, g.Cols, v[0], v[1]));
            }
            foreach (var p in k["probes"]!.AsArray())
            {
                double x = p![0]!.GetValue<double>(), y = p[1]!.GetValue<double>();
                var cell = g.CellAt(x, y);
                var wantCell = p[2] is JsonArray a ? (a[0]!.GetValue<int>(), a[1]!.GetValue<int>()) : ((int, int)?)null;
                Assert.Equal(wantCell, cell);
                Assert.Equal(p[3]!.GetValue<int>(), g.StripIconAt(x, y));
                Assert.Equal(p[4]!.GetValue<bool>(), g.InLight(x, y));
            }
        }
    }
}
