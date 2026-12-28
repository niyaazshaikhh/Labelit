using System;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using V = Corel.Interop.VGCore;

class Phase0CorelProof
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

    static double R(double v) { return Math.Round(v, 3); }

    static string ColorSummary(V.Color c)
    {
        string type = c.Type.ToString().Replace("cdrColor", "").Replace("cdr", "");
        if (type == "CMYK") return "CMYK(" + c.CMYKCyan + "," + c.CMYKMagenta + "," + c.CMYKYellow + "," + c.CMYKBlack + ")";
        if (type == "RGB") return "RGB(" + c.RGBRed + "," + c.RGBGreen + "," + c.RGBBlue + ")";
        if (type == "Gray") return "Gray(" + c.Gray + ")";
        return type + (c.IsSpot ? ":" + c.SpotColorName : "");
    }

    static void WalkShapes(V.Shapes shapes, int pageIndex, string layerName, int parentStaticId, List<Dictionary<string, object>> outList)
    {
        int count = shapes.Count;
        for (int i = 1; i <= count; i++)
        {
            V.Shape s = shapes[i];
            string stype = s.Type.ToString().Replace("cdr", "").Replace("Shape", "");
            var row = new Dictionary<string, object>();
            row["page"] = pageIndex;
            row["layer"] = layerName;
            row["order"] = i;
            row["staticId"] = s.StaticID;
            row["name"] = s.Name ?? "";
            row["type"] = stype;
            row["parentStaticId"] = parentStaticId;
            double x, y, w, h;
            s.GetBoundingBox(out x, out y, out w, out h, false);
            row["bboxMM"] = new[] { R(x), R(y), R(w), R(h) };
            row["rotationDeg"] = R(s.RotationAngle);
            try { row["visible"] = s.Visible; } catch { }
            try
            {
                if (stype != "Group" && stype != "Guideline")
                {
                    var fill = s.Fill;
                    string ft = fill.Type.ToString().Replace("cdr", "");
                    row["fillType"] = ft;
                    if (ft == "UniformFill") row["fillColor"] = ColorSummary(fill.UniformColor);
                    var ol = s.Outline;
                    string ot = ol.Type.ToString().Replace("cdr", "");
                    row["outlineType"] = ot;
                    if (ot != "NoOutline")
                    {
                        row["outlineWidthMM"] = R(ol.Width);
                        row["outlineColor"] = ColorSummary(ol.Color);
                    }
                }
            }
            catch (Exception ex) { row["styleErr"] = ex.HResult.ToString("X8"); }

            if (stype == "Text")
            {
                try
                {
                    var story = s.Text.Story;
                    row["textPreview"] = story.Text;
                    row["font"] = story.Font;
                    row["sizePt"] = R(story.Size);
                }
                catch (Exception ex) { row["textErr"] = ex.HResult.ToString("X8"); }
            }

            outList.Add(row);

            if (stype == "Group" || stype.EndsWith("Group"))
            {
                WalkShapes(s.Shapes, pageIndex, layerName, s.StaticID, outList);
            }
        }
    }

    static string CreateSyntheticSample(V.IVGApplication app, string targetPath)
    {
        V.Document doc = app.CreateDocument();
        try
        {
            doc.Unit = V.cdrUnit.cdrMillimeter;
            V.Page p1 = doc.Pages[1];
            p1.Name = "Front Cover";
            p1.SetSize(90, 50);

            V.Shape rect = p1.ActiveLayer.CreateRectangle2(5, 5, 80, 40, 3, 3, 3, 3);
            rect.Name = "CoverBorder";
            rect.Fill.ApplyUniformFill(app.CreateCMYKColor(0, 10, 20, 0));
            rect.Outline.SetProperties(0.3, Color: app.CreateCMYKColor(0, 0, 0, 100));

            V.Shape ell = p1.ActiveLayer.CreateEllipse2(45, 35, 4, 4);
            ell.Name = "CircleDetail";
            ell.Fill.ApplyNoFill();
            ell.Outline.SetProperties(0.25, Color: app.CreateCMYKColor(100, 0, 0, 0));

            V.Shape txt = p1.ActiveLayer.CreateArtisticText(14, 18, "SYNTHETIC TEST", Font: "Arial", Size: 14);
            txt.Name = "BrandTitle";
            txt.Fill.ApplyUniformFill(app.CreateCMYKColor(0, 100, 100, 0));

            V.Page p2 = doc.AddPages(1);
            p2.Activate();
            p2.Name = "Cutline";
            p2.SetSize(90, 50);
            V.Shape cut = p2.ActiveLayer.CreateRectangle2(5, 5, 80, 40, 3, 3, 3, 3);
            cut.Name = "DieLine";
            cut.Fill.ApplyNoFill();
            cut.Outline.SetProperties(0.15, Color: app.CreateCMYKColor(0, 100, 0, 0));

            var saveOpts = app.CreateStructSaveAsOptions();
            saveOpts.Overwrite = false;
            saveOpts.Filter = V.cdrFilter.cdrCDR;
            doc.SaveAs(targetPath, saveOpts);
        }
        finally
        {
            doc.Dirty = false;
            ((V.IVGDocument)doc).Close();
        }
        return targetPath;
    }

    static List<string> ListZipEntries(string cdrPath)
    {
        var entries = new List<string>();
        try
        {
            using (var zip = ZipFile.OpenRead(cdrPath))
            {
                foreach (var e in zip.Entries) entries.Add(e.FullName + " (" + e.Length + "B)");
            }
        }
        catch (Exception ex) { entries.Add("NOT_ZIP: " + ex.Message); }
        return entries;
    }

    [STAThread]
    static int Main(string[] args)
    {
        string workDir = args[0];
        Directory.CreateDirectory(workDir);
        string samplePath = Path.Combine(workDir, "synthetic_sample.cdr");
        if (File.Exists(samplePath)) File.Delete(samplePath);

        var existing = Process.GetProcessesByName("CorelDRW").Select(p => p.Id).ToArray();
        V.IVGApplication app = null;
        int pid = 0;
        var json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };

        try
        {
            app = (V.IVGApplication)Activator.CreateInstance(Type.GetTypeFromProgID("CorelDRAW.Application.24", true));
            GetWindowThreadProcessId(new IntPtr(app.AppWindow.Handle), out pid);
            bool isPreexisting = existing.Contains(pid);
            Console.WriteLine("INSTANCE pid=" + pid + " preexisting=" + isPreexisting + " visible=" + app.Visible + " docs=" + app.Documents.Count + " version=" + app.VersionMajor + "." + app.VersionMinor + "." + app.VersionBuild);
            if (pid == 0 || app.Visible || app.Documents.Count != 0 || app.VersionMajor != 24)
            {
                Console.WriteLine("STOP unsafe or busy Corel instance");
                return 2;
            }

            bool prevEvents = app.EventsEnabled;
            bool prevOpt = app.Optimization;
            try
            {
                app.EventsEnabled = false;
                app.Optimization = true;

                // Step 1: Create synthetic sample CDR
                CreateSyntheticSample(app, samplePath);
                string hashBefore = Sha256Hex(samplePath);
                long bytesBefore = new FileInfo(samplePath).Length;
                DateTime mtimeBefore = File.GetLastWriteTimeUtc(samplePath);
                var zipEntries = ListZipEntries(samplePath);

                // Step 2: Open READ-ONLY via OpenDocumentAsCopy
                var sw = Stopwatch.StartNew();
                var openOpts = app.CreateStructOpenOptions();
                V.Document doc = app.OpenDocumentAsCopy(samplePath, openOpts);
                var pages = new List<Dictionary<string, object>>();
                var objects = new List<Dictionary<string, object>>();
                var previews = new List<string>();
                try
                {
                    doc.Unit = V.cdrUnit.cdrMillimeter;
                    for (int pi = 1; pi <= doc.Pages.Count; pi++)
                    {
                        V.Page p = doc.Pages[pi];
                        p.Activate();
                        var pRow = new Dictionary<string, object>();
                        pRow["index"] = pi;
                        pRow["name"] = p.Name;
                        pRow["widthMM"] = R(p.SizeWidth);
                        pRow["heightMM"] = R(p.SizeHeight);

                        var layerList = new List<Dictionary<string, object>>();
                        for (int li = 1; li <= p.Layers.Count; li++)
                        {
                            V.Layer l = p.Layers[li];
                            if (l.Master) continue;
                            layerList.Add(new Dictionary<string, object> {
                                { "name", l.Name }, { "visible", l.Visible }, { "printable", l.Printable }, { "editable", l.Editable }, { "shapeCount", l.Shapes.Count }
                            });
                            WalkShapes(l.Shapes, pi, l.Name, 0, objects);
                        }
                        pRow["layers"] = layerList;
                        pages.Add(pRow);

                        // Export preview PNG
                        string pngPath = Path.Combine(workDir, "preview_p" + pi + ".png");
                        var bounds = app.CreateRect(p.LeftX, p.BottomY, p.SizeWidth, p.SizeHeight);
                        int w = 900;
                        int h = (int)Math.Round(w * (p.SizeHeight / p.SizeWidth));
                        int dpi = Math.Max(72, (int)Math.Round(25.4 * w / p.SizeWidth));
                        var filter = doc.ExportBitmap(pngPath, V.cdrFilter.cdrPNG, V.cdrExportRange.cdrCurrentPage,
                            V.cdrImageType.cdrRGBColorImage, w, h, dpi, dpi, V.cdrAntiAliasingType.cdrNormalAntiAliasing,
                            false, false, true, false, V.cdrCompressionType.cdrCompressionNone, ExportArea: bounds);
                        filter.Finish();
                        previews.Add(pngPath + " (" + new FileInfo(pngPath).Length + "B, " + w + "x" + h + ")");
                    }
                }
                finally
                {
                    doc.Dirty = false;
                    ((V.IVGDocument)doc).Close();
                }
                long elapsedMs = sw.ElapsedMilliseconds;

                // Step 3: Verify hash unchanged
                string hashAfter = Sha256Hex(samplePath);
                long bytesAfter = new FileInfo(samplePath).Length;
                DateTime mtimeAfter = File.GetLastWriteTimeUtc(samplePath);

                // Step 4: Verify StaticID stability across a second OpenDocumentAsCopy
                var doc2 = app.OpenDocumentAsCopy(samplePath, app.CreateStructOpenOptions());
                var staticIds2 = new List<int>();
                try
                {
                    for (int pi = 1; pi <= doc2.Pages.Count; pi++)
                    {
                        foreach (V.Layer l in doc2.Pages[pi].Layers)
                        {
                            if (l.Master) continue;
                            foreach (V.Shape sh in l.Shapes) staticIds2.Add(sh.StaticID);
                        }
                    }
                }
                finally
                {
                    doc2.Dirty = false;
                    ((V.IVGDocument)doc2).Close();
                }
                var staticIds1 = objects.Select(o => (int)o["staticId"]).ToList();
                bool staticIdsMatch = staticIds1.SequenceEqual(staticIds2);

                var summary = new Dictionary<string, object> {
                    { "samplePath", samplePath },
                    { "bytesBefore", bytesBefore },
                    { "bytesAfter", bytesAfter },
                    { "sha256Before", hashBefore },
                    { "sha256After", hashAfter },
                    { "hashUnchanged", hashBefore == hashAfter },
                    { "mtimeUnchanged", mtimeBefore == mtimeAfter },
                    { "elapsedMs", elapsedMs },
                    { "staticIdsStableAcrossReopen", staticIdsMatch },
                    { "zipEntries", zipEntries },
                    { "previews", previews },
                    { "pages", pages },
                    { "objects", objects }
                };
                string outJson = Path.Combine(workDir, "proof_result.json");
                File.WriteAllText(outJson, json.Serialize(summary), new UTF8Encoding(false));
                Console.WriteLine("HASH_UNCHANGED=" + (hashBefore == hashAfter));
                Console.WriteLine("MTIME_UNCHANGED=" + (mtimeBefore == mtimeAfter));
                Console.WriteLine("STATIC_IDS_STABLE=" + staticIdsMatch);
                Console.WriteLine("OBJECTS=" + objects.Count + " PAGES=" + pages.Count + " MS=" + elapsedMs);
                Console.WriteLine("RESULT=" + outJson);
                return 0;
            }
            finally
            {
                app.Optimization = prevOpt;
                app.EventsEnabled = prevEvents;
                if (!isPreexisting && !app.Visible && app.Documents.Count == 0) app.Quit();
            }
        }
        catch (Exception ex)
        {
            Console.WriteLine("ERROR " + ex.GetType().Name + " 0x" + ex.HResult.ToString("X8") + ": " + ex.Message);
            return 1;
        }
    }
}
