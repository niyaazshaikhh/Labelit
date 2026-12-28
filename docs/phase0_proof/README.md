# Phase 0 CorelDRAW 2022 Read-Only Proof

`Phase0CorelProof.cs` creates a 2-page **synthetic** `.cdr`, reopens it read-only via `OpenDocumentAsCopy`, exports page PNG previews, extracts page/layer/object metadata, checks `Shape.StaticID` stability across two opens, verifies SHA-256 and UTC mtime remain unchanged, and exits cleanly.

## Compile & Run (Windows, CorelDRAW 2022)

```powershell
& "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /platform:x64 /target:exe `
  /out:Phase0CorelProof.exe `
  /r:"C:\Program Files\Corel\CorelDRAW Graphics Suite 2022\Programs64\Assemblies\Corel.Interop.VGCore.dll" `
  /r:System.Web.Extensions.dll /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll `
  Phase0CorelProof.cs

.\Phase0CorelProof.exe .\proof_out
```

Compiled `.exe` and `.cdr` artifacts are gitignored. See `proof_result.json` for the captured 2026-12-28 run (`24.1.360`, `841 ms`, hash unchanged, `StaticID` stable).
