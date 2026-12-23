using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.Drawing.Imaging;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace RandomSlideshow;

static class Program
{
    static List<string> images = new();
    static List<int> order = new();
    static int pos = 0;
    static System.Windows.Forms.Timer? timer;
    static int intervalMs = 5000;
    static bool isPlaying = true;
    static List<string> infoParts = new();
    static Form? form;
    static PictureBox? pic;
    static Image? currentImage;
    static int screenIdx = 0;
    static bool helpOn = false;
    static bool hideMaps = false;          // M: snapshot squares on/off
    static bool hideText = false;          // T: overlay block on/off
    static bool hideExif = false;          // X: EXIF block only on/off
    static double[]? gps = null;          // current photo's fix, for the G key
    static Image? mapNear;                // location snapshot trio (near /
    static Image? mapMid;                 // mid / far squares) for the current
    static Image? mapFar;                 // photo (generator --maps)
    static string? statusText = null;     // transient on-screen note (the P
    static System.Windows.Forms.Timer? statusTimer;   // key): no console here

    // The panel ? / H opens. The keys are the whole interface, so the screen
    // says so instead of pointing at a manual. (No F line: the Windows
    // viewers are fit-only by design.)
    static readonly string[] HelpLines =
    {
        "Photo Slideshow — the available keys",
        "",
        "Space / Enter    play or pause",
        "Left / Right     previous / next photo",
        "S                next display",
        "E                open in Explorer",
        "G                the photo's GPS fix, on the map (when it has one)",
        "P                screenshot -> Pictures\\random-shots",
        "M                hide / show the map tiles",
        "T                hide / show the overlay text",
        "X                hide / show the EXIF info",
        "R                4 or 8 seconds per slide",
        "mouse            left next, right previous; clicking pauses and copies",
        "? or H           this panel",
        "Esc              quit",
        "",
        "Windows viewer (.NET 10 WinForms) — the Linux port is photoshow.",
    };

    [STAThread]
    static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();

        string dir = args.Length > 0 ? args[0].Trim().Trim('"') : PickFolder() ?? "";
        if (string.IsNullOrEmpty(dir)) Environment.Exit(0);
        if (args.Length > 1 && int.TryParse(args[1], out int secs) && secs > 0)
        {
            long ms = (long)secs * 1000;
            if (ms <= int.MaxValue) intervalMs = (int)ms;
        }

        if (!Directory.Exists(dir))
        {
            MessageBox.Show($"Directory not found:\n{dir}", "Slideshow (Random)", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Environment.Exit(1);
        }

        string[] exts = { "*.jpg", "*.jpeg", "*.png", "*.bmp", "*.gif", "*.tiff", "*.tif" };
        CollectImages(dir, exts, images);

        if (images.Count == 0)
        {
            MessageBox.Show($"No images found in:\n{dir}", "Slideshow (Random)", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            Environment.Exit(1);
        }

        // (No sort here: the Fisher-Yates shuffle below randomizes every
        // permutation, so a sort would be unobservable - the one here was
        // dead, 2026-12-19 audit.)

        order = new List<int>(images.Count);
        for (int i = 0; i < images.Count; i++) order.Add(i);
        var rng = new Random();
        for (int i = order.Count - 1; i > 0; i--)
        {
            int j = rng.Next(i + 1);
            (order[i], order[j]) = (order[j], order[i]);
        }

        form = new Form
        {
            Text = "Slideshow (Random)",
            FormBorderStyle = FormBorderStyle.None,
            BackColor = Color.Black,
            KeyPreview = true,
            StartPosition = FormStartPosition.Manual,
        };
        ApplyScreen();

        pic = new PictureBox
        {
            Dock = DockStyle.Fill,
            SizeMode = PictureBoxSizeMode.Zoom,
            BackColor = Color.Black,
        };
        form.Controls.Add(pic);

        pic.Paint += Pic_Paint;

        timer = new System.Windows.Forms.Timer { Interval = intervalMs };
        timer.Tick += (_, _) =>
        {
            if (isPlaying)
                Advance(+1);
        };
        timer.Start();

        form.KeyDown += (_, e) =>
        {
            switch (e.KeyCode)
            {
                case Keys.Escape:
                    Environment.Exit(0);
                    break;
                case Keys.Space:
                case Keys.Enter:
                    if (isPlaying)
                        isPlaying = false;
                    else
                    {
                        isPlaying = true;
                        Advance(+1);
                    }
                    break;
                case Keys.Left:
                    isPlaying = false;
                    Advance(-1);
                    break;
                case Keys.Right:
                    isPlaying = false;
                    Advance(+1);
                    break;
                case Keys.S:
                    screenIdx = (screenIdx + 1) % Screen.AllScreens.Length;
                    ApplyScreen();
                    break;
                case Keys.E:
                    OpenInExplorer();
                    break;
                case Keys.H:
                // VK 191 is the physical US '/' key: shifted it is '?',
                // unshifted '/', and BOTH open the panel (photoshow
                // parity, 2026-12-15 - the Shift guard made '/' dead).
                // On other layouts '?' lives elsewhere, so H is the
                // universal spelling.
                case Keys.OemQuestion:
                    helpOn = !helpOn;
                    pic?.Invalidate();
                    break;
                case Keys.G:
                    OpenMap();
                    break;
                case Keys.P:
                    TakeScreenshot();
                    break;
                case Keys.M:
                    hideMaps = !hideMaps;
                    ShowStatus(hideMaps ? "map tiles hidden" : "map tiles shown");
                    break;
                case Keys.T:
                    hideText = !hideText;
                    ShowStatus(hideText ? "overlay text hidden" : "overlay text shown");
                    break;
                case Keys.X:
                    hideExif = !hideExif;
                    ShowStatus(hideExif ? "EXIF info hidden" : "EXIF info shown");
                    break;
                case Keys.R:
                    intervalMs = intervalMs == 4000 ? 8000 : 4000;
                    if (timer != null) timer.Interval = intervalMs;
                    ShowStatus($"{intervalMs / 1000} s per slide");
                    break;
            }
        };

        pic.MouseClick += (_, e) =>
        {
            isPlaying = false;
            try { Clipboard.SetText(images[order[pos]]); } catch { }
            if (e.Button == MouseButtons.Left) Advance(+1);
            else if (e.Button == MouseButtons.Right) Advance(-1);
        };

        Advance(0);
        Application.Run(form);
        Environment.Exit(0);
    }

    static void Pic_Paint(object? sender, PaintEventArgs e)
    {
        if (pic == null) return;
        var g = e.Graphics;

        int cw = pic.ClientSize.Width;
        int ch = pic.ClientSize.Height;

        int index = order[pos];
        // Same ordering photoshow settled on: the inside-out path first, then
        // the counter, then the EXIF block.
        var lines = new List<string>();
        lines.AddRange(PathLines(images[index]));
        lines.Add($"{pos + 1}/{images.Count}");
        // X hides only the EXIF block; path and counter stay (T clears all).
        if (!hideExif)
            lines.AddRange(infoParts);
        if (!isPlaying)
        {
            lines.Add("[PAUSED]");
            lines.Add("? = help");
        }
        // T clears the overlay block but leaves the transient status toast:
        // it is the only feedback the Windows viewers have for M/T/R (no
        // console there), and it fades after four seconds either way.
        if (hideText)
            lines.Clear();
        if (statusText != null)
            lines.Add(statusText);

        // Typography carries the rules photoshow settled on: overlay font is
        // screen height / 80 (12 minimum), padding is font/3, line step is
        // font+4, and the shadow offsets follow the font size so small text
        // stays clean. Everything here is in the paint coordinate space - the
        // same space ch lives in - so the 1/80 ratio holds at any display
        // scaling; only the Font constructor needs the DPI, because WinForms
        // fonts are in points. (2026-12-15 audit: fontPx used to be converted
        // to physical pixels first, which double-scaled step/pad/shadow on
        // non-100% displays.)
        float dpi = pic.DeviceDpi > 0 ? pic.DeviceDpi : 96f;
        int fontPx = Math.Max(12, ch / 80);
        using var font = new Font("Segoe UI", fontPx * 72f / dpi);
        int step = fontPx + 4;
        int pad = Math.Max(8, fontPx / 3);

        // Layout gate (owner ruling 2026-12-19, refined the same day): the
        // bottom band (text bottom-left + snapshot row across the bottom +
        // photo lifted clear of it) runs ONLY when the photo is width-limited
        // - it touches both sides and leaves black bars top and bottom, so the
        // band covers nothing; the photo lifts until its bottom clears the
        // band, but only when the free vertical space allows. Every other
        // photo (portrait with side bars, exact aspect) keeps the 2026-12-17
        // arrangement: text top-left, stack bottom-left, photo shifted right
        // where the free space allows (rulings A+B). Layout runs before the
        // photo is painted because the photo's position depends on it;
        // Z-order unchanged - the photo still goes down first.
        int textW = 0;
        foreach (var line in lines)
            textW = Math.Max(textW, TextRenderer.MeasureText(line, font).Width);
        int textH = lines.Count * step;
        bool wide = false;
        var rowBox = default(MapBoxRow);
        var stackBox = default(MapBoxStack);
        if (currentImage != null && cw > 0 && ch > 0)
        {
            float scale = Math.Min((float)cw / currentImage.Width, (float)ch / currentImage.Height);
            int iw = (int)(currentImage.Width * scale);
            int ih = (int)(currentImage.Height * scale);
            wide = iw == cw && ih < ch;
            int photoX = (cw - iw) / 2;
            int photoY = (ch - ih) / 2;
            bool hasMaps = !hideMaps && (mapNear != null || mapMid != null || mapFar != null);
            if (hasMaps && wide)
            {
                rowBox = MapLayoutRow(cw, ch, iw, ih, textW, textH);
                photoY = rowBox.PhotoY;
            }
            else if (hasMaps)
            {
                stackBox = MapLayoutStack(cw, ch, iw, ih, pad + textH);
                photoX = stackBox.PhotoX;
            }
            g.DrawImage(currentImage, photoX, photoY, iw, ih);
        }

        // White text over a dark drop shadow. The shadow is a handful of offset
        // copies, so a line stays readable crossing a bright sky as well as a
        // dark foreground.
        using var shadow = new SolidBrush(Color.FromArgb(215, 0, 0, 0));
        using var fg = new SolidBrush(Color.White);
        int k = Math.Max(1, fontPx / 20);
        int[][] offsets = { new[] { k, k }, new[] { -k, k }, new[] { k, -k }, new[] { -k, -k }, new[] { 0, k + 1 } };
        // Bottom-left anchor on the wide branch (ruling 2026-12-19): the last
        // line's bottom sits at ch - pad; the +4 undoes the line-step slack so
        // the block hugs pad. The 2026-12-17 arrangement keeps it top-left.
        int textY0 = wide ? ch - pad - textH + 4 : pad;
        for (int i = 0; i < lines.Count; i++)
        {
            float y = textY0 + i * step;
            foreach (var o in offsets)
                g.DrawString(lines[i], font, shadow, pad + o[0], y + o[1]);
            g.DrawString(lines[i], font, fg, pad, y);
        }

        // Location snapshots: the wide branch paints the ROW (near/mid/far
        // left to right after the text block, photo already lifted above it);
        // every other photo paints the 2026-12-17 bottom-left STACK. Geometry
        // is pure functions - every branch provable, no window. A missing file
        // (no GPS fix, or a uniform-area tier the generator refused) simply
        // draws no box.
        int gap = pad;
        if (wide)
        {
            if (rowBox.Count >= 1 && mapNear != null)
                DrawMapSquare(g, mapNear, rowBox.X0, rowBox.Y, rowBox.Size);
            if (rowBox.Count >= 2 && mapMid != null)
                DrawMapSquare(g, mapMid, rowBox.X0 + rowBox.Size + gap, rowBox.Y, rowBox.Size);
            if (rowBox.Count >= 3 && mapFar != null)
                DrawMapSquare(g, mapFar, rowBox.X0 + 2 * (rowBox.Size + gap), rowBox.Y, rowBox.Size);
        }
        else
        {
            if (stackBox.Count >= 1 && mapNear != null)
                DrawMapSquare(g, mapNear, stackBox.X, stackBox.NearY, stackBox.Size);
            if (stackBox.Count >= 2 && mapMid != null)
                DrawMapSquare(g, mapMid, stackBox.X, stackBox.MidY, stackBox.Size);
            if (stackBox.Count >= 3 && mapFar != null)
                DrawMapSquare(g, mapFar, stackBox.X, stackBox.FarY, stackBox.Size);
        }

        if (helpOn)
        {
            // The help panel: a dark band across the middle of the screen
            // with the key list on it, readable over any photo.
            int block = step * HelpLines.Length;
            int y0 = Math.Max(pad, (ch - block) / 2);
            using var bandBrush = new SolidBrush(Color.FromArgb(205, 0, 0, 0));
            g.FillRectangle(bandBrush, 0, y0 - pad, cw, block + 2 * pad);
            for (int i = 0; i < HelpLines.Length; i++)
            {
                float y = y0 + i * step;
                foreach (var o in offsets)
                    g.DrawString(HelpLines[i], font, shadow, pad + o[0], y + o[1]);
                g.DrawString(HelpLines[i], font, fg, pad, y);
            }
        }

    }

    // P: screenshot of the screen - the window's own pixels as displayed,
    // grabbed from the screen itself. Saved as PNG under Pictures with a
    // timestamp and the photo's name. photoshow parity: S stays "next
    // display"; P is the shot, and the path is said on screen because this
    // viewer has no console.
    static void TakeScreenshot()
    {
        try
        {
            string dir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.MyPictures),
                "random-shots");
            Directory.CreateDirectory(dir);
            string stem = Path.GetFileNameWithoutExtension(images[order[pos]]);
            foreach (char c in Path.GetInvalidFileNameChars())
                stem = stem.Replace(c, '_');
            string file = Path.Combine(dir,
                DateTime.Now.ToString("yyyyMMdd-HHmmss") + "_" + stem + ".png");
            var rect = form!.RectangleToScreen(form.ClientRectangle);
            using (var bmp = new Bitmap(rect.Width, rect.Height))
            using (var gfx = Graphics.FromImage(bmp))
            {
                gfx.CopyFromScreen(rect.Location, Point.Empty, bmp.Size);
                bmp.Save(file, ImageFormat.Png);
            }
            ShowStatus("screenshot saved: " + file);
        }
        catch (Exception exc)
        {
            ShowStatus("screenshot failed: " + exc.Message);
        }
    }

    // The transient note TakeScreenshot leaves in the overlay: four seconds,
    // then the overlay is back to normal.
    static void ShowStatus(string text)
    {
        statusText = text;
        pic?.Invalidate();
        statusTimer?.Dispose();
        statusTimer = new System.Windows.Forms.Timer { Interval = 4000 };
        statusTimer.Tick += (_, _) =>
        {
            statusTimer?.Dispose();
            statusTimer = null;
            statusText = null;
            pic?.Invalidate();
        };
        statusTimer.Start();
    }

    // One painted location-snapshot square: the (square) map stretched to the
    // box with a hairline border, so a bright map edge still reads against a
    // bright photo. Maps are generated square, so no aspect distortion.
    static void DrawMapSquare(Graphics g, Image img, int x, int y, int size)
    {
        try
        {
            g.DrawImage(img, x, y, size, size);
            using var pen = new Pen(Color.FromArgb(200, 255, 255, 255), 1f);
            g.DrawRectangle(pen, x, y, size, size);
        }
        catch { }
    }

    // Geometry for the snapshot squares. Two arrangements behind one gate
    // (owner ruling 2026-12-19, refined the same day): the ROW (text
    // bottom-left, squares left-to-right across the bottom right of the text,
    // photo lifted clear of the band when the free vertical space allows)
    // runs ONLY when the photo is width-limited - it touches both sides and
    // leaves black bars top and bottom, so the band covers nothing. Every
    // other photo (portrait with side bars, exact aspect) keeps the
    // 2026-12-17 STACK: text top-left, squares bottom-left three-deep, photo
    // shifted right where the free space allows (rulings A+B). Pure and
    // static - the harness proves every branch without a window. Everything
    // in paint space (the space ch lives in), the same rule the overlay
    // typography follows, so display scaling never double-applies. Ladder
    // within each: base ch/4 (row also width-limited to the space right of
    // the text); shrink-to-fit all three with floor ch/16, then drop far
    // (mid+near), then near-only, then skip. Count: 0 = skip, 1 = near only,
    // 2 = mid+near, 3 = all three.
    readonly record struct MapBoxRow(int Size, int X0, int Y, int Count, int PhotoY);
    readonly record struct MapBoxStack(int Size, int X, int NearY, int MidY, int FarY, int Count, int PhotoX);

    static MapBoxRow MapLayoutRow(int cw, int ch, int iw, int ih, int textW, int textH)
    {
        int pad = Math.Max(8, Math.Max(12, ch / 80) / 3);  // overlay pad rule
        int gap = pad;
        int floor = ch / 16;                               // shrink-to-fit floor
        int avail = cw - textW - 3 * pad;                  // row width right of text
        int s = Math.Min(ch / 4, avail);                   // quarter height per box
        int size = 0, count = 0;
        if (s >= floor)
        {
            if (3 * s + 2 * gap <= avail) { size = s; count = 3; }
            else
            {
                int s2 = (avail - 2 * gap) / 3;            // shrink to fit all three
                if (s2 >= floor) { size = s2; count = 3; }
                else
                {
                    int s3 = Math.Min(s, (avail - gap) / 2);  // drop far: mid+near
                    if (s3 >= floor) { size = s3; count = 2; }
                    else
                    {
                        int s4 = Math.Min(s, avail);        // near only
                        if (s4 >= floor) { size = s4; count = 1; }
                    }
                }
            }
        }
        int centeredY = (ch - ih) / 2;
        if (count == 0) return new MapBoxRow(0, 0, 0, 0, centeredY);
        // One row across the bottom, bottom-anchored at pad, first square a
        // gap right of the text block. The photo lifts until its bottom
        // clears the band - the top of whichever is taller, text block or row
        // - but only when the free vertical space allows (ruling 2026-12-19).
        int y = ch - pad - size;
        int bandTop = ch - pad - Math.Max(textH, size);
        int photoY = bandTop - ih >= 0 ? Math.Min(centeredY, bandTop - ih) : centeredY;
        return new MapBoxRow(size, pad + textW + gap, y, count, photoY);
    }

    // The 2026-12-17 stack, verbatim: bottom-left three-deep, bottom-anchored
    // at pad, bottom-to-top far/mid/near; ruling B shifts the photo right as
    // far as the free right space allows.
    static MapBoxStack MapLayoutStack(int cw, int ch, int iw, int ih, int textBottom)
    {
        int pad = Math.Max(8, Math.Max(12, ch / 80) / 3);  // overlay pad rule
        int gap = pad;
        int floor = ch / 16;                               // shrink-to-fit floor
        int centered = (cw - iw) / 2;                      // photo x, unshifted
        int s = Math.Min(ch / 4, cw - 2 * pad);            // quarter height per box
        int size = 0, count = 0;
        if (s >= floor)
        {
            int top = textBottom + gap;
            int avail = ch - top - pad;
            if (3 * s + 2 * gap <= avail) { size = s; count = 3; }
            else
            {
                int s2 = (avail - 2 * gap) / 3;            // shrink to fit all three
                if (s2 >= floor) { size = s2; count = 3; }
                else
                {
                    int s3 = Math.Min(s, (avail - gap) / 2);  // drop far: mid+near
                    if (s3 >= floor) { size = s3; count = 2; }
                    else
                    {
                        int s4 = Math.Min(s, avail);        // near only
                        if (s4 >= floor) { size = s4; count = 1; }
                    }
                }
            }
        }
        if (count == 0) return new MapBoxStack(0, 0, 0, 0, 0, 0, centered);
        int nearY, midY = 0, farY = 0;
        if (count == 3)
        {
            farY = ch - pad - size;          // far square's bottom edge at ch - pad
            midY = farY - gap - size;
            nearY = midY - gap - size;
        }
        else if (count == 2)
        {
            midY = ch - pad - size;
            nearY = midY - gap - size;
        }
        else
        {
            nearY = ch - pad - size;         // near only, same anchor
        }
        int want = pad + size + pad - centered;
        int room = cw - iw - centered;
        return new MapBoxStack(size, pad, nearY, midY, farY, count,
            centered + Math.Min(Math.Max(0, want), room));
    }

    static void ApplyScreen()
    {
        form!.Bounds = Screen.AllScreens[screenIdx % Screen.AllScreens.Length].Bounds;
    }

    // 'G' shows the current photo's GPS fix (and pauses the show). GPXSee
    // is the map, and it understands geo: URIs (RFC 5870); the OS routes
    // geo: to GPXSee when it is installed. Without a handler, fall back
    // to an OpenStreetMap permalink of the exact spot (GPXSee ships no
    // arm64-Linux binary, so the web map - not a download page - is the
    // fallback everywhere). With a Chrome-family browser present the map
    // opens as an --app window: relaunching the same file:// URL reuses
    // AND re-navigates the one window (verified 2026-12-15), so repeated
    // G presses move the pin instead of stacking tabs.
    static string? AppBrowser()
    {
        string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        string pf86 = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86);
        string lad = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        foreach (string c in new[]
                 {
                     Path.Combine(pf, @"Microsoft\Edge\Application\msedge.exe"),
                     Path.Combine(pf86, @"Microsoft\Edge\Application\msedge.exe"),
                     Path.Combine(pf, @"Google\Chrome\Application\chrome.exe"),
                     Path.Combine(pf86, @"Google\Chrome\Application\chrome.exe"),
                     Path.Combine(lad, @"Google\Chrome\Application\chrome.exe"),
                     Path.Combine(pf, @"BraveSoftware\Brave-Browser\Application\brave.exe"),
                     Path.Combine(lad, @"BraveSoftware\Brave-Browser\Application\brave.exe"),
                 })
            if (File.Exists(c)) return c;
        return null;
    }

    static void OpenMap()
    {
        if (gps == null) return;
        isPlaying = false;
        // Invariant culture: on a comma-decimal locale (de-DE etc.) the
        // default formatting would emit 'geo:48,858093,2,...' - the decimal
        // comma collides with the RFC 5870 coordinate separator.
        // "G8" = 8 significant digits: owner rule 2026-12-17 (~metre
        // precision). G8 counts significant digits, not decimals - the old
        // F6 was too coarse for 3-digit longitudes.
        string lat = gps[0].ToString("G8", CultureInfo.InvariantCulture);
        string lon = gps[1].ToString("G8", CultureInfo.InvariantCulture);
        try
        {
            Process.Start(new ProcessStartInfo($"geo:{lat},{lon}") { UseShellExecute = true });
        }
        catch
        {
            // mlat/mlon centers and pins; #map= sets the zoom.
            string osm = $"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=16/{lat}/{lon}";
            try
            {
                string? browser = AppBrowser();
                if (browser != null)
                {
                    // Fixed-path redirect page: the --app window is keyed
                    // to THIS url, so every G reloads the same window onto
                    // the new fix. Per-process name (2026-12-19 audit): one
                    // shared name meant concurrent viewers (and photoshow.py,
                    // which had the same historical name) clobbered each
                    // other's page.
                    string mapPath = Path.Combine(Path.GetTempPath(), $"photoshow_map_{Environment.ProcessId}.html");
                    File.WriteAllText(mapPath,
                        "<!DOCTYPE html><html><head><title>photoshow GPS fix</title>"
                        + $"<meta http-equiv=\"refresh\" content=\"0; url={osm}\">"
                        + "</head><body>GPS fix: "
                        + $"<a href=\"{osm}\">OpenStreetMap</a></body></html>");
                    Process.Start(browser, "--app=" + new Uri(mapPath).AbsoluteUri);
                }
                else
                {
                    Process.Start(new ProcessStartInfo(osm) { UseShellExecute = true });
                }
            }
            catch { }
        }
        pic?.Invalidate();
    }

    // 'E' opens Explorer with the current photo selected. The window is
    // borderless and fullscreen, so this is how you get at the file itself.
    static void OpenInExplorer()
    {
        string path = images[order[pos]];
        if (!File.Exists(path)) return;
        isPlaying = false;
        try
        {
            Process.Start(new ProcessStartInfo("explorer.exe", $"/select,\"{path}\"")
            {
                UseShellExecute = true,
            });
        }
        catch { }
        pic?.Invalidate();
    }

    // Recurse directories, skipping ones we cannot read; collect files matching exts.
    static void CollectImages(string dir, string[] exts, List<string> into)
    {
        foreach (var ext in exts)
        {
            try { into.AddRange(Directory.GetFiles(dir, ext)); }
            catch (Exception ex) when (ex is UnauthorizedAccessException || ex is PathTooLongException || ex is IOException) { }
        }

        string[] subdirs;
        try { subdirs = Directory.GetDirectories(dir); }
        catch (Exception ex) when (ex is UnauthorizedAccessException || ex is PathTooLongException || ex is IOException) { return; }
        foreach (var sd in subdirs)
        {
            // Dot dirs (.thumbs, .lr, .git...) hold generated or user state,
            // not photos - the generator keeps all of it there and the Python
            // viewer skips dot dirs too. A Hidden attribute would not help:
            // GetDirectories returns hidden dirs as well.
            if (Path.GetFileName(sd).StartsWith('.')) continue;

            // Junctions and symlinks point elsewhere - following one back up
            // the tree (or to C:\) would loop enumeration forever.
            try
            {
                if (File.GetAttributes(sd).HasFlag(FileAttributes.ReparsePoint)) continue;
            }
            catch (Exception ex) when (ex is UnauthorizedAccessException || ex is PathTooLongException || ex is IOException) { continue; }
            CollectImages(sd, exts, into);
        }
    }

    static void Advance(int dir)
    {
        pos = (pos + dir + order.Count) % order.Count;
        ShowImage();
    }

    static void ShowImage()
    {
        string path = images[order[pos]];
        string name = Path.GetFileName(path);
        try
        {
            // Image.FromStream needs the stream alive for the image's lifetime;
            // read bytes first and make a pixel copy that survives disposal.
            byte[] data = File.ReadAllBytes(path);
            using var ms = new MemoryStream(data);
            using var img = Image.FromStream(ms);
            img.RotateFlip(GetRotateFlip(img));

            infoParts = BuildInfo(img, path);
            currentImage?.Dispose();
            currentImage = new Bitmap(img);
            LoadMaps(path);
        }
        catch
        {
            infoParts = new List<string> { $"Cannot load: {name}" };
            currentImage?.Dispose();
            currentImage = null;
            gps = null;
            ClearMaps();
        }
        pic?.Invalidate();
    }

    // Location snapshots beside the photo: .thumbs/<key>_map_near.jpg,
    // <key>_map_mid.jpg + <key>_map_far.jpg (generator --maps, owner ruling
    // 2026-12-17, 3-box spec). Missing files are normal - no GPS fix, a
    // uniform-area tier the generator refused, or maps not generated yet -
    // and just mean no box for that tier.
    static void LoadMaps(string photoPath)
    {
        ClearMaps();
        try
        {
            string dir = Path.GetDirectoryName(photoPath) ?? "";
            string key = AssetKey(Path.GetFileName(photoPath));
            string nearPath = Path.Combine(dir, ".thumbs", key + "_map_near.jpg");
            string midPath = Path.Combine(dir, ".thumbs", key + "_map_mid.jpg");
            string farPath = Path.Combine(dir, ".thumbs", key + "_map_far.jpg");
            mapNear = LoadMapImage(nearPath);
            mapMid = LoadMapImage(midPath);
            mapFar = LoadMapImage(farPath);
        }
        catch { }
    }

    static void ClearMaps()
    {
        mapNear?.Dispose();
        mapNear = null;
        mapMid?.Dispose();
        mapMid = null;
        mapFar?.Dispose();
        mapFar = null;
    }

    static Image? LoadMapImage(string path)
    {
        try
        {
            if (!File.Exists(path)) return null;
            // Same stream-lifetime rule as the main photo: bytes first, then
            // a pixel copy that survives disposal.
            byte[] data = File.ReadAllBytes(path);
            using var ms = new MemoryStream(data);
            using var img = Image.FromStream(ms);
            return new Bitmap(img);
        }
        catch
        {
            return null;
        }
    }

    // Mirror of generate_gallery.asset_key: 'IMG_1.heic' -> 'IMG_1_heic'
    // (stem, underscore, lower-cased extension without the dot). The viewer
    // must derive map names exactly the way the generator writes them.
    static string AssetKey(string fileName)
    {
        string stem = Path.GetFileNameWithoutExtension(fileName);
        string ext = Path.GetExtension(fileName).TrimStart('.').ToLowerInvariant();
        return stem + "_" + ext;
    }

    static List<string> BuildInfo(Image img, string path)
    {
        var parts = new List<string>();
        parts.Add($"{img.Width}x{img.Height}");

        var fi = new FileInfo(path);
        parts.Add(HumanSize(fi.Length));

        string? make = null;
        string? model = null;
        string? focal = null;
        string? shutter = null;
        string? aperture = null;
        string? iso = null;
        string? bias = null;
        (double, double, double)? latDms = null, lonDms = null;
        string? latRef = null, lonRef = null;

        foreach (var p in img.PropertyItems)
        {
            switch (p.Id)
            {
                case 0x010F:
                    make = DecodeString(p);
                    break;
                case 0x0110:
                    model = DecodeString(p);
                    break;
                case 0xA405:              // FocalLengthIn35mmFilm (41989)
                    // Type-checked like every NUMERIC sibling reader
                    // (SHORT = 3); length alone misread a BYTE-typed tag
                    // (2026-12-19 audit). The string readers don't need it:
                    // they can't suffer the width-misread class.
                    if (p.Type == 3 && p.Value != null && p.Value.Length >= 2)
                        focal = $"{BitConverter.ToInt16(p.Value, 0)}mm (35mm equiv)";
                    break;
                case 0x920A:
                    double? fl = ExifRational(p);
                    if (fl.HasValue && fl.Value > 0) focal = $"{fl:0.#}mm";
                    break;
                case 0x829A:              // ExposureTime: shutter speed, in seconds
                    double? exp = ExifRational(p);
                    if (exp.HasValue && exp.Value > 0)
                        shutter = exp.Value >= 1 ? $"{exp:0.##} s" : $"1/{Math.Round(1 / exp.Value):0.#} s";
                    break;
                case 0x829D:              // FNumber
                    double? fn = ExifRational(p);
                    if (fn.HasValue && fn.Value > 0) aperture = $"f/{fn:0.#}";
                    break;
                case 0x8827:              // ISOSpeedRatings
                    int? isov = ExifShort(p);
                    if (isov.HasValue && isov.Value > 0) iso = $"ISO {isov}";
                    break;
                case 0x9204:              // ExposureBiasValue, signed
                    double? ev = ExifSignedRational(p);
                    if (ev.HasValue && Math.Abs(ev.Value) > 0.01) bias = $"{ev:+0.#;-0.#} EV";
                    break;
                case 0x0001:              // GPSLatitudeRef: N or S
                    latRef = DecodeString(p);
                    break;
                case 0x0002:              // GPSLatitude: deg, min, sec
                    latDms = ExifRationalTriple(p);
                    break;
                case 0x0003:              // GPSLongitudeRef: E or W
                    lonRef = DecodeString(p);
                    break;
                case 0x0004:              // GPSLongitude: deg, min, sec
                    lonDms = ExifRationalTriple(p);
                    break;
            }
        }

        string? camera = CameraName(make, model);
        if (camera != null && camera.Trim().Length > 0)
            parts.Add(camera.Trim());
        if (focal != null)
            parts.Add(focal);
        if (aperture != null)
            parts.Add(aperture);
        if (shutter != null)
            parts.Add(shutter);
        if (iso != null)
            parts.Add(iso);
        if (bias != null)
            parts.Add(bias);

        // GPS: decimal degrees from the DMS rationals, kept for the G key.
        // A 0,0 pair is a fix the camera never got, so it counts as no data
        // — like every other missing tag, the marker is simply left out.
        // The overlay shows a bare "GPS" marker, not the numbers.
        gps = null;
        double? lat = DmsToDecimal(latDms, latRef);
        double? lon = DmsToDecimal(lonDms, lonRef);
        if (lat.HasValue && lon.HasValue &&
            !(Math.Abs(lat.Value) < 1e-7 && Math.Abs(lon.Value) < 1e-7))
        {
            gps = new[] { lat.Value, lon.Value };
            parts.Add("GPS");
        }

        return parts;
    }

    // GPS coordinates arrive as three rationals: deg, min, sec (type 5).
    static (double, double, double)? ExifRationalTriple(PropertyItem p)
    {
        if (p.Type != 5) return null;      // siblings check the type; so do we
        var v = p.Value;
        if (v == null || v.Length < 24) return null;
        double At(int off)
        {
            uint num = BitConverter.ToUInt32(v, off);
            uint den = BitConverter.ToUInt32(v, off + 4);
            return den != 0 ? num / (double)den : 0;
        }
        return (At(0), At(8), At(16));
    }

    static double? DmsToDecimal((double, double, double)? dms, string? reference)
    {
        if (dms == null) return null;
        var (d, m, s) = dms.Value;
        double v = d + m / 60.0 + s / 3600.0;
        if (reference != null)
        {
            string r = reference.Trim().ToUpperInvariant();
            if (r == "S" || r == "W") v = -v;
        }
        return v;
    }

    // EXIF rationals are two 32-bit integers: unsigned (type 5) for shutter and
    // aperture, signed (type 10) for exposure bias. A few cameras store the
    // shutter speed as a plain long instead, so accept that shape too.
    static double? ExifRational(PropertyItem p)
    {
        var v = p.Value;
        if (v == null) return null;
        if (p.Type == 10) return ExifSignedRational(p);
        if (v.Length >= 8)
        {
            int num = (int)BitConverter.ToUInt32(v, 0);
            int den = (int)BitConverter.ToUInt32(v, 4);
            if (den != 0) return num / (double)den;
        }
        else if (v.Length >= 4)
        {
            uint whole = BitConverter.ToUInt32(v, 0);
            if (whole > 0) return whole;
        }
        return null;
    }

    static double? ExifSignedRational(PropertyItem p)
    {
        var v = p.Value;
        if (v == null || v.Length < 8) return null;
        int num = BitConverter.ToInt32(v, 0);
        int den = BitConverter.ToInt32(v, 4);
        if (den == 0) return null;
        return num / (double)den;
    }

    static int? ExifShort(PropertyItem p)
    {
        var v = p.Value;
        if (v == null || v.Length == 0) return null;
        if (p.Type == 3 && v.Length >= 2) return BitConverter.ToUInt16(v, 0);
        if (p.Type == 4 && v.Length >= 4) return (int)BitConverter.ToUInt32(v, 0);
        if (v.Length == 1) return v[0];      // some cameras store ISO as a byte
        return null;
    }

    static string? PickFolder()
    {
        using var dlg = new FolderBrowserDialog
        {
            Description = "Select photo directory",
            UseDescriptionForTitle = true,
            ShowNewFolderButton = false,
            AutoUpgradeEnabled = true,
        };
        return dlg.ShowDialog() == DialogResult.OK ? dlg.SelectedPath : null;
    }

    static RotateFlipType GetRotateFlip(Image img)
    {
        foreach (var p in img.PropertyItems)
        {
            if (p.Id == 0x0112 && p.Value != null && p.Value.Length >= 2)
            {
                int o = BitConverter.ToInt16(p.Value, 0);
                return o switch
                {
                    2 => RotateFlipType.RotateNoneFlipX,
                    3 => RotateFlipType.Rotate180FlipNone,
                    4 => RotateFlipType.RotateNoneFlipY,
                    5 => RotateFlipType.Rotate90FlipX,
                    6 => RotateFlipType.Rotate90FlipNone,
                    7 => RotateFlipType.Rotate270FlipX,
                    8 => RotateFlipType.Rotate270FlipNone,
                    _ => RotateFlipType.RotateNoneFlipNone,
                };
            }
        }
        return RotateFlipType.RotateNoneFlipNone;
    }

    static string DecodeString(PropertyItem p)
    {
        if (p.Value == null) return "";
        var sb = new StringBuilder();
        foreach (byte b in p.Value)
            if (b != 0) sb.Append((char)b);
        return sb.ToString().Trim();
    }

    // The path from the inside out: the file, then its directory, then each
    // level up to the drive root. The distinguishing part of a photo's name
    // is at the END of the path, so that is the line worth having at the top,
    // and the block stays the same height however deep the tree gets. (Port
    // of photoshow's path_lines; Windows paths are absolute, so the start
    // directory is already among the levels shown — no separate root line.)
    static List<string> PathLines(string path)
    {
        var segs = path.Split(new[] { '\\', '/' }, StringSplitOptions.None);
        var parts = segs.Where(s => s.Length > 0 && s != ".").ToList();
        if (parts.Count == 0) return new List<string> { path };
        var lines = new List<string> { parts[parts.Count - 1] };
        for (int i = parts.Count - 2; i >= 0; i--)
            lines.Add(parts[i] + "/");
        return lines;
    }

    // Camera named once, without its legal tail: 'NIKON CORPORATION' +
    // 'NIKON D850' prints 'NIKON D850'. These words are dropped before the
    // make is compared with the model. (Port of photoshow's MAKE_NOISE.)
    static readonly HashSet<string> MakeNoise = new(StringComparer.Ordinal)
    { "corporation", "corp", "company", "co", "inc", "limited", "ltd",
      "ag", "gmbh", "kg", "kabushiki", "gaisha", "kisha", "group",
      "kk", "sa", "srl", "spa", "pty", "ab", "as", "oy", "nv", "bv",
      "technologies", "technology", "optical", "imaging", "systems",
      "electronics", "industries", "camera" };

    // Brands the overlay never prints: the model name already says the maker.
    // Owner's decision 2026-12-15: 'Apple' + 'iPhone 14 Pro' prints 'iPhone
    // 14 Pro'. (Mirror of photoshow's REDUNDANT_BRANDS — keep in sync.)
    static readonly HashSet<string> RedundantBrands = new(StringComparer.Ordinal)
    { "apple" };

    // Lower-case alphanumeric words of a string, punctuation as separators.
    static List<string> Words(string s)
    {
        var outList = new List<string>();
        var cur = new StringBuilder();
        foreach (var ch in s.ToLowerInvariant())
        {
            if (char.IsLetterOrDigit(ch)) cur.Append(ch);
            else if (cur.Length > 0) { outList.Add(cur.ToString()); cur.Clear(); }
        }
        if (cur.Length > 0) outList.Add(cur.ToString());
        return outList;
    }

    // The maker string without its legal tail: 'OLYMPUS CORPORATION' becomes
    // 'OLYMPUS', 'Leica Camera AG' becomes 'Leica'.
    static string CleanMake(string make)
    {
        var keep = make.Split(' ', StringSplitOptions.RemoveEmptyEntries)
                       .Where(t => !MakeNoise.Contains(t.Trim(".,;()".ToCharArray()).ToLowerInvariant()));
        string joined = string.Join(' ', keep).Trim();
        return joined.Length > 0 ? joined : make.Trim();
    }

    // Say the brand once. If every real word of the maker already appears in
    // the model, print the model alone; otherwise both stay, because
    // 'SONY' + 'ILCE-7RM4' is not a repeat.
    static string? CameraName(string? make, string? model)
    {
        make = (make ?? "").Trim();
        model = (model ?? "").Trim();
        if (make.Length == 0) return model.Length > 0 ? model : null;
        if (model.Length == 0) return CleanMake(make);
        var real = Words(make).Where(w => !MakeNoise.Contains(w)).ToList();
        var modelWords = new HashSet<string>(Words(model));
        if (real.Count > 0 && real.All(w => RedundantBrands.Contains(w) || modelWords.Contains(w)))
            return model;
        return CleanMake(make) + " " + model;
    }

    static string HumanSize(long bytes)
    {
        if (bytes >= 1073741824) return $"{bytes / 1073741824.0:0.0} GB";
        if (bytes >= 1048576) return $"{bytes / 1048576.0:0.0} MB";
        if (bytes >= 1024) return $"{bytes / 1024:0} KB";
        return $"{bytes} B";
    }
}
