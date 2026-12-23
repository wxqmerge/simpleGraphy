using System;
using System.IO;
using System.IO.Compression;

class Installer
{
    static int Main(string[] args)
    {
        bool quiet = args.Length > 0 &&
            (args[0] == "--quiet" || args[0] == "/s" || args[0] == "-q");

        // install.exe only ever runs from its own folder (that is where the
        // .bat wrappers sit). The old fallback baked the build machine's
        // absolute path into the binary - a tracked file in a public repo -
        // and could only ever fire on that one machine, so it is gone
        // (2026-12-15 audit).
        string src = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        if (!File.Exists(Path.Combine(src, "rename_dates.bat")))
        {
            Console.WriteLine("ERROR: Could not find the SendTo apps folder.");
            Console.WriteLine("Run install.exe from inside the sendto_install folder.");
            if (!quiet)
            {
                if (Console.IsInputRedirected) Console.ReadLine();
                else Console.ReadKey();
            }
            return 1;
        }

        string userProfile = Environment.GetEnvironmentVariable("USERPROFILE");
        if (string.IsNullOrEmpty(userProfile))
        {
            // Path.Combine(null, ...) used to throw ArgumentNullException
            // before any output (2026-12-19 audit)
            Console.WriteLine("FAIL USERPROFILE is not set - cannot determine install target");
            return 2;
        }
        string bin = Path.Combine(userProfile, "bin");
        string sendto = Environment.GetFolderPath(Environment.SpecialFolder.SendTo);
        Directory.CreateDirectory(bin);
        Directory.CreateDirectory(sendto);

        int ok = 0;
        int fail = 0;

        string[] apps =
        {
            "rename_dates.bat",
            "make_date_folders.bat",
            "move_jpg.bat",
            "make_pan.bat",
            "name_albums.bat",
            "browser.bat",
            "random.bat"
        };
        string[] helpers =
        {
            "rename_dates.ps1",
            "make_date_folders.ps1",
            "make_pan.ps1",
            "name_albums.ps1"
        };
        string[] stale =
        {
            "organize_photos.bat",
            "organize_photos.ps1",
            "slideshow.bat"
        };
        string[] dists =
        {
            "slideshow",
            "random",
            "browser"
        };

        Console.WriteLine("Installing simpleGraphy apps");
        Console.WriteLine("  from   : " + src);
        Console.WriteLine("  bin    : " + bin);
        Console.WriteLine("  SendTo : " + sendto);
        Console.WriteLine();

        foreach (string a in apps)
        {
            string s = Path.Combine(src, a);
            ok += Copy(s, Path.Combine(bin, a), ref fail);
            ok += Copy(s, Path.Combine(sendto, a), ref fail);
        }
        foreach (string p in helpers)
        {
            ok += Copy(Path.Combine(src, p), Path.Combine(bin, p), ref fail);
        }

        // bin only on purpose: a SendTo entry would be a menu item that deletes
        // the other menu items.
        ok += Copy(Path.Combine(src, "uninstall.bat"), Path.Combine(bin, "uninstall.bat"), ref fail);
        foreach (string d in dists)
        {
            string tdir = Path.Combine(bin, d);

            // Preferred: the app's exe sitting right next to install.exe, so copying
            // the sendto_install folder alone is enough to install on another machine.
            string flat = Path.Combine(src, d + ".exe");
            string[] distDirs =
            {
                Path.Combine(src, d, "dist"),
                Path.Combine(src, "..", d, "dist")
            };

            if (File.Exists(flat))
            {
                Directory.CreateDirectory(tdir);
                ok += Copy(flat, Path.Combine(tdir, d + ".exe"), ref fail);
                continue;
            }

            // Fallback: a build output folder (self-contained folder or classic
            // framework-dependent publish). Copied file-for-file.
            string sdir = null;
            foreach (string cand in distDirs)
            {
                if (File.Exists(Path.Combine(cand, d + ".exe"))) { sdir = cand; break; }
            }
            if (sdir == null)
            {
                Console.WriteLine("MISS " + d + "   looked in:");
                Console.WriteLine("       " + Path.GetFullPath(flat));
                foreach (string cand in distDirs)
                    Console.WriteLine("       " + Path.GetFullPath(Path.Combine(cand, d + ".exe")));
                Console.WriteLine("     Put " + d + ".exe next to install.exe, or build it:");
                Console.WriteLine("       dotnet publish " + d + " -c Release -r win-x64 --self-contained true");
                fail++;
                continue;
            }
            Directory.CreateDirectory(tdir);
            foreach (string f in Directory.GetFiles(sdir))
            {
                ok += Copy(f, Path.Combine(tdir, Path.GetFileName(f)), ref fail);
            }
        }

        // Portable ExifTool: shipped as a zip to keep this folder tidy. The helper
        // scripts look for %USERPROFILE%\bin\exiftool.exe, and the Windows build
        // needs its exiftool_files\ beside it, so the whole thing is unpacked to bin.
        string[] zips = Directory.GetFiles(src, "exiftool*.zip");
        if (zips.Length > 0)
        {
            Array.Sort(zips);
            string zipPath = zips[zips.Length - 1];
            if (zips.Length > 1)
                Console.WriteLine("NOTE multiple exiftool*.zip found - using " +
                    Path.GetFileName(zipPath) + " (alphabetically last; keep exactly one)");

            // Integrity first: the README documents the expected sha256, and
            // a tampered zip is a real threat when the folder travels by USB
            // (2026-12-15 audit). A sidecar named <zip>.sha256 beside it is
            // checked when present; no sidecar means warn and continue.
            bool trusted = true;
            string sidecar = zipPath + ".sha256";
            if (File.Exists(sidecar))
            {
                string expected = File.ReadAllText(sidecar).Trim();
                int sp = expected.IndexOf(' ');          // tolerate "hash  filename"
                if (sp > 0) expected = expected.Substring(0, sp).Trim();
                using (var sha = System.Security.Cryptography.SHA256.Create())
                using (var fs = File.OpenRead(zipPath))
                {
                    string actual = BitConverter.ToString(sha.ComputeHash(fs))
                        .Replace("-", "").ToLowerInvariant();
                    if (!string.Equals(actual, expected.Trim().ToLowerInvariant(),
                                       StringComparison.OrdinalIgnoreCase))
                    {
                        Console.WriteLine("FAIL sha256 " + Path.GetFileName(zipPath) +
                            " does not match " + Path.GetFileName(sidecar));
                        Console.WriteLine("     expected " + expected);
                        Console.WriteLine("     actual   " + actual);
                        Console.WriteLine("     the zip is NOT unpacked - re-download it (README has the link)");
                        fail++;
                        trusted = false;
                    }
                    else
                    {
                        Console.WriteLine("OK   sha256 " + Path.GetFileName(zipPath) + " verified");
                    }
                }
            }
            else
            {
                Console.WriteLine("NOTE no " + Path.GetFileName(sidecar) +
                    " - zip hash NOT verified (see README for the expected hash)");
            }

            if (trusted)
            {
                // Replace outright. The launcher only works with the matching
                // exiftool_files, and an old one would leave stale dlls and Perl
                // modules mixed in with the new ones.
                string old = Path.Combine(bin, "exiftool.exe");
                if (File.Exists(old))
                {
                    Console.WriteLine("UPD  replacing the ExifTool already in bin");
                    RemoveExiftool(bin);
                }
                ok += ExtractExiftool(zipPath, bin, ref fail);
            }
        }
        else
        {
            Console.WriteLine("NOTE no exiftool*.zip beside install.exe -");
            Console.WriteLine("     rename_dates / make_date_folders will skip undated photos");
        }

        foreach (string s in stale)
        {
            TryDelete(Path.Combine(bin, s));
            TryDelete(Path.Combine(sendto, s));
        }

        Console.WriteLine();
        Console.WriteLine("Done. Copied: " + ok + "   Failed: " + fail);
        Console.WriteLine("Right-click files/folders > Send to > make_pan.bat / random.bat (browser) ...");
        if (!quiet)
        {
            if (Console.IsInputRedirected) Console.ReadLine();
            else Console.ReadKey();
        }
        return fail == 0 ? 0 : 2;
    }

    // Unpacks the ExifTool Windows zip into bin: drops the archive's top-level
    // folder, renames exiftool(-k).exe to exiftool.exe, and keeps exiftool_files\
    // next to it (the launcher cannot run without that folder).
    static int ExtractExiftool(string zipPath, string bin, ref int fail)
    {
        int count = 0;
        try
        {
            using (ZipArchive zip = ZipFile.OpenRead(zipPath))
            {
                foreach (ZipArchiveEntry e in zip.Entries)
                {
                    if (e.FullName.EndsWith("/")) continue;
                    string name = e.FullName.Replace('\\', '/');
                    // Wrapper-folder handling (2026-12-19 audit): strip the
                    // first path segment only when the entry is not already
                    // at the expected level. The old code stripped blindly,
                    // so a FLAT zip whose entries begin exiftool_files/ had
                    // its prefix removed, matched nothing, and extracted 0
                    // files while still printing OK. (A root-level bare exe
                    // has no slash and was never broken by this.)
                    int marker = name.IndexOf("exiftool_files/", StringComparison.Ordinal);
                    if (marker > 0) name = name.Substring(marker);
                    else if (marker < 0)
                    {
                        int slash = name.IndexOf('/');
                        if (slash >= 0) name = name.Substring(slash + 1);
                    }
                    if (name == "exiftool(-k).exe") name = "exiftool.exe";
                    else if (!name.StartsWith("exiftool_files/")) continue;

                    string dest = Path.Combine(bin, name.Replace('/', Path.DirectorySeparatorChar));
                    // Zip-slip guard: the prefix filter above passes entries
                    // like 'pkg/exiftool_files/../../evil.bat', and Path.Combine
                    // resolves them above bin. A tampered zip travelling by USB
                    // is the threat model (2026-12-15 audit).
                    string fullBin = Path.GetFullPath(bin)
                        .TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
                    if (!Path.GetFullPath(dest).StartsWith(fullBin,
                            StringComparison.OrdinalIgnoreCase))
                    {
                        Console.WriteLine("FAIL unsafe zip entry (escapes bin): " + e.FullName);
                        fail++;
                        continue;
                    }
                    Directory.CreateDirectory(Path.GetDirectoryName(dest));
                    e.ExtractToFile(dest, true);
                    count++;
                }
            }
            if (count == 0)
            {
                // A zip that yielded nothing is not an OK (2026-12-19 audit:
                // the old code printed a success line with "0 files")
                Console.WriteLine("FAIL " + Path.GetFileName(zipPath) +
                    " contains no exiftool files");
                fail++;
                return 0;
            }
            Console.WriteLine("OK   " + Path.Combine(bin, "exiftool.exe") +
                "   (" + count + " files from " + Path.GetFileName(zipPath) + ")");
            return 1;
        }
        catch (Exception ex)
        {
            Console.WriteLine("FAIL unpack " + Path.GetFileName(zipPath) + "   " + ex.Message);
            fail++;
            return 0;
        }
    }

    // Clears an existing ExifTool out of bin before a new one is unpacked: the
    // launcher only works with its matching exiftool_files, and leaving the old
    // tree in place would mix two versions' dlls and Perl modules.
    static void RemoveExiftool(string bin)
    {
        try
        {
            string exe = Path.Combine(bin, "exiftool.exe");
            if (File.Exists(exe)) File.Delete(exe);
            string files = Path.Combine(bin, "exiftool_files");
            if (Directory.Exists(files)) Directory.Delete(files, true);
        }
        catch (Exception ex)
        {
            Console.WriteLine("FAIL remove ExifTool   " + ex.Message);
            Console.WriteLine("     (the new one is unpacked over the top anyway)");
        }
    }

    static void TryDelete(string path)
    {
        try
        {
            if (File.Exists(path))
            {
                File.Delete(path);
                Console.WriteLine("DEL  " + path + "   (old name)");
            }
        }
        catch (Exception ex)
        {
            Console.WriteLine("FAIL delete " + path + "   " + ex.Message);
        }
    }

    static int Copy(string srcFile, string dstFile, ref int fail)
    {
        try
        {
            if (!File.Exists(srcFile))
            {
                Console.WriteLine("MISS " + srcFile);
                fail++;
                return 0;
            }
            File.Copy(srcFile, dstFile, true);
            Console.WriteLine("OK   " + dstFile);
            return 1;
        }
        catch (Exception ex)
        {
            Console.WriteLine("FAIL " + dstFile + "   " + ex.Message);
            fail++;
            return 0;
        }
    }
}
