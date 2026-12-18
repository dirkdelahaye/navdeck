using NavDeck.Core;

namespace NavDeck.Core.Tests;

public class LayoutTextSyncTests
{
    [Fact]
    public void StoredFormShowsUntilTheUserEdits()
    {
        var s = new LayoutTextSync();
        Assert.Equal("canon", s.TextToShow("canon"));
        s.Edited();
        Assert.True(s.UserText);
        Assert.Null(s.TextToShow("canon"));  // the user's edits stay in the box
        Assert.Null(s.TextToShow(null));
    }

    [Fact]
    public void UseOrAVisualChangeHandsTheBoxBack()
    {
        var s = new LayoutTextSync();
        s.Edited();
        s.Used();
        Assert.Equal("canon", s.TextToShow("canon"));
        s.Edited();
        s.VisualChanged();
        Assert.False(s.UserText);
        Assert.Equal("canon", s.TextToShow("canon"));
    }
}

public class LayoutTextLinesTests
{
    [Theory]
    [InlineData("a\rbb\rccc", 1, 0)]
    [InlineData("a\rbb\rccc", 2, 2)]
    [InlineData("a\rbb\rccc", 3, 5)]
    [InlineData("a\r\nbb\r\nccc", 3, 7)]
    [InlineData("a\nbb\nccc", 2, 2)]
    [InlineData("a\rbb", 9, 4)]
    public void LineStart(string text, int line, int start) =>
        Assert.Equal(start, LayoutTextLines.LineStart(text, line));

    [Fact]
    public void LineLengthAndNormalize()
    {
        Assert.Equal(2, LayoutTextLines.LineLength("a\rbb\rccc", 2));
        Assert.Equal(3, LayoutTextLines.LineLength("a\rbb\rccc", 5));
        Assert.Equal("a\nb\nc", LayoutTextLines.Normalize("a\r\nb\rc"));
    }

    [Fact]
    public void KeyLineFindsTheKeysTable()
    {
        const string text = "[layout]\rrows = 3\r\r[tiles.temp]\rrow = 0\r\r[buttons.temp_2]  # mine\rrow = 1\r[buttons.\"odd id\"]";
        Assert.Equal(4, LayoutTextLines.KeyLine(text, "tiles", "temp"));
        Assert.Equal(7, LayoutTextLines.KeyLine(text, "buttons", "temp_2"));
        Assert.Equal(9, LayoutTextLines.KeyLine(text, "buttons", "odd id"));
        Assert.Null(LayoutTextLines.KeyLine(text, "buttons", "temp"));
    }
}
