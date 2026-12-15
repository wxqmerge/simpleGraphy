using System.Diagnostics;
using System.Drawing;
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

        images.Sort(StringComparer.OrdinalIgnoreCase);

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
        if (currentImage != null && cw > 0 && ch > 0)
        {
            float scale = Math.Min((float)cw / currentImage.Width, (float)ch / currentImage.Height);
            int iw = (int)(currentImage.Width * scale);
            int ih = (int)(currentImage.Height * scale);
            g.DrawImage(currentImage, (cw - iw) / 2, (ch - ih) / 2, iw, ih);
        }

        int index = order[pos];
        string status = isPlaying ? "" : "[PAUSED]   E = open in Explorer";

        var lines = new List<string>
        {
            $"{pos + 1}/{images.Count}",
        };
        lines.AddRange(PathLines(images[index]));
        lines.AddRange(infoParts);
        if (!string.IsNullOrEmpty(status))
            lines.Add(status);

        var font = new Font("Segoe UI", 12f);
        int h = (int)font.Height;
        int pad = 10;

        // White text over a dark drop shadow. The shadow is a handful of offset
        // copies, so a line stays readable crossing a bright sky as well as a
        // dark foreground.
        var shadow = new SolidBrush(Color.FromArgb(215, 0, 0, 0));
        var fg = new SolidBrush(Color.White);
        int[][] offsets = { new[] { 2, 2 }, new[] { -2, 2 }, new[] { 2, -2 }, new[] { -2, -2 }, new[] { 0, 3 } };
        for (int i = 0; i < lines.Count; i++)
        {
            float y = pad + i * h;
            foreach (var o in offsets)
                g.DrawString(lines[i], font, shadow, pad + o[0], y + o[1]);
            g.DrawString(lines[i], font, fg, pad, y);
        }

        font.Dispose();
        fg.Dispose();
        shadow.Dispose();
    }

    static void ApplyScreen()
    {
        form!.Bounds = Screen.AllScreens[screenIdx % Screen.AllScreens.Length].Bounds;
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
            CollectImages(sd, exts, into);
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
        }
        catch
        {
            infoParts = new List<string> { $"Cannot load: {name}" };
            currentImage?.Dispose();
            currentImage = null;
        }
        pic?.Invalidate();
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
                    if (p.Value != null && p.Value.Length >= 2)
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

        return parts;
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
        if (real.Count > 0 && real.All(w => modelWords.Contains(w))) return model;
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
