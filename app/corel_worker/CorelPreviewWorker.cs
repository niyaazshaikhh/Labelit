// Read-only CorelDRAW 2022 high-resolution page-1 preview worker.
// Safety rules (from PLAN.md):
// 1. NEVER attach to, alter, or close a pre-existing CorelDRAW session (exits with status="corel_busy").
// 2. Opens ONLY via OpenDocumentAsCopy (never modifies original file).
// 3. Emits {"event":"started","corel_pid":<pid>} immediately so parent can terminate ONLY that PID on timeout.
// 4. Closes document without saving and quits its own hidden CorelDRAW instance cleanly.

using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using V = Corel.Interop.VGCore;

class CorelPreviewWorker
{
    [DllImport("user32.dll")]
    static extern uint GetWindowThreadProcessId(IntPtr h, out int pid);

    static string Sha256Hex(string path)
    {
        using (var sha = SHA256.Create())
        using (var fs = File.OpenRead(path))
        {
            return BitConverter.ToString(sha.ComputeHash(fs)).Replace("-", "").ToLowerInvariant();
        }
    }

    static void Emit(JavaScriptSerializer ser, object obj)
    {
        Console.WriteLine(ser.Serialize(obj));
        Console.Out.Flush();
    }

    static int Main(string[] args)
    {
        var ser = new JavaScriptSerializer();
        if (args.Length < 2)
        {
            Emit(ser, new { status = "error", error_code = "bad_args", message = "Usage: corel_worker.exe <input.cdr> <output.png> [max_px]" });
            return 2;
        }

        string inputPath = Path.GetFullPath(args[0]);
        string outputPath = Path.GetFullPath(args[1]);
        int maxPx = 1200;
        if (args.Length >= 3) int.TryParse(args[2], out maxPx);
        if (maxPx < 256) maxPx = 256;
        if (maxPx > 2400) maxPx = 2400;

        if (!File.Exists(inputPath))
        {
            Emit(ser, new { status = "error", error_code = "not_found", message = "Input file not found" });
            return 3;
        }

        // Rule: Never interfere with a user's running CorelDRAW session
        var existing = Process.GetProcessesByName("CorelDRW");
        if (existing.Length > 0)
        {
            Emit(ser, new { status = "corel_busy", error_code = "corel_busy", message = "CorelDRAW is already running; skipping background render to protect your session." });
            return 0;
        }

        var sw = Stopwatch.StartNew();
        V.IVGApplication app = null;
        V.Document doc = null;
        int corelPid = 0;

        try
        {
            string beforeHash = Sha256Hex(inputPath);
            Type t = Type.GetTypeFromProgID("CorelDRAW.Application.24");
            if (t == null)
            {
                Emit(ser, new { status = "error", error_code = "corel_missing", message = "CorelDRAW 2022 COM ProgID not registered." });
                return 4;
            }

            app = (V.IVGApplication)Activator.CreateInstance(t);
            try { app.Visible = false; } catch { }
            try { GetWindowThreadProcessId((IntPtr)app.AppWindow.Handle, out corelPid); } catch { }
            if (corelPid <= 0)
            {
                var afterSpawn = Process.GetProcessesByName("CorelDRW");
                if (afterSpawn.Length == 1) corelPid = afterSpawn[0].Id;
            }
            Emit(ser, new { @event = "started", corel_pid = corelPid });

            try { app.Optimization = true; } catch { }

            doc = app.OpenDocumentAsCopy(inputPath);
            if (doc == null)
            {
                Emit(ser, new { status = "error", error_code = "open_failed", corel_pid = corelPid, message = "OpenDocumentAsCopy returned null." });
                return 5;
            }

            V.Page page = doc.Pages[1];
            double pw = Math.Max(1.0, page.SizeWidth);
            double ph = Math.Max(1.0, page.SizeHeight);
            int outW, outH;
            if (pw >= ph)
            {
                outW = maxPx;
                outH = Math.Max(1, (int)Math.Round(maxPx * (ph / pw)));
            }
            else
            {
                outH = maxPx;
                outW = Math.Max(1, (int)Math.Round(maxPx * (pw / ph)));
            }

            string outDir = Path.GetDirectoryName(outputPath);
            if (!string.IsNullOrEmpty(outDir)) Directory.CreateDirectory(outDir);
            string tmpOut = outputPath + ".tmp.png";
            if (File.Exists(tmpOut)) File.Delete(tmpOut);

            var filter = doc.ExportBitmap(
                tmpOut,
                V.cdrFilter.cdrPNG,
                V.cdrExportRange.cdrCurrentPage,
                V.cdrImageType.cdrRGBColorImage,
                outW,
                outH,
                72,
                72,
                V.cdrAntiAliasingType.cdrNormalAntiAliasing,
                false,
                true,
                true,
                false,
                V.cdrCompressionType.cdrCompressionNone,
                null
            );
            filter.Finish();

            if (File.Exists(outputPath)) File.Delete(outputPath);
            File.Move(tmpOut, outputPath);

            try { doc.Dirty = false; } catch { }
            doc.Close();
            doc = null;

            string afterHash = Sha256Hex(inputPath);
            bool unchanged = string.Equals(beforeHash, afterHash, StringComparison.OrdinalIgnoreCase);

            Emit(ser, new
            {
                status = unchanged ? "ok" : "hash_mismatch",
                corel_pid = corelPid,
                elapsed_ms = sw.ElapsedMilliseconds,
                width = outW,
                height = outH,
                hash_unchanged = unchanged,
                output_path = outputPath
            });
            return unchanged ? 0 : 6;
        }
        catch (COMException cex)
        {
            Emit(ser, new { status = "error", error_code = "com_" + cex.HResult.ToString("X8"), corel_pid = corelPid, elapsed_ms = sw.ElapsedMilliseconds, message = cex.Message });
            return 10;
        }
        catch (Exception ex)
        {
            Emit(ser, new { status = "error", error_code = ex.GetType().Name, corel_pid = corelPid, elapsed_ms = sw.ElapsedMilliseconds, message = ex.Message });
            return 11;
        }
        finally
        {
            try
            {
                if (doc != null)
                {
                    try { doc.Dirty = false; } catch { }
                    doc.Close();
                }
            }
            catch { }
            try
            {
                if (app != null) app.Quit();
            }
            catch { }
        }
    }
}
