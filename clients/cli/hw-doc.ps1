<#
.SYNOPSIS
    hw-doc — Hardware Datasheet & Dev-Board Hub CLI for Windows PowerShell.
.DESCRIPTION
    Configure server via -u/--url, $env:HW_DOCS_URL, or comma-separated $env:HW_DOCS_URLS.
    Default fallback: http://127.0.0.1:8091
#>

[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CliArgs
)

$ErrorActionPreference = "Stop"

function Show-Usage {
@"
hw-doc — Hardware Datasheet & Dev-Board Hub CLI (Windows PowerShell)

Usage:
  hw-doc [-u|--url <http://host:8091>] <command> [args...]

Commands:
  search <query> [-d <device>] [-c <category>] [-n <limit>]
      Page-level full-text search (SQLite FTS5); returns doc_id, exact page, and snippet.
  catalog [category]
      List all indexed devices and documents (L1 catalog).
  card <device>
      Display the L2 README.md quick-reference card for a device.
  pages <doc_id> <start_page> [end_page]
      Read exact page text from a document (default 1 page, max 8 pages per call).
  push <file_or_dir...> [-c|--category <cat>] [-d|--device <slug>]
      Batch-upload PDF/MD/TXT/CSV/image/ZIP files for auto-classification & dedup.
  ingest [--all]
      Trigger immediate 99-inbox/ scan (add --all to also rescan existing category dirs).
  health
      Check hw-docs server connectivity and stats.

Environment:
  HW_DOCS_URL   Single server URL (default: http://127.0.0.1:8091)
  HW_DOCS_URLS  Comma-separated failover URLs (e.g. http://host1:8091,http://host2:8091)
"@
}

function Fail([string]$Message) {
    Write-Error $Message
    exit 1
}

$argList = [System.Collections.Generic.List[string]]::new()
if ($CliArgs) {
    foreach ($a in $CliArgs) { $argList.Add($a) }
}

$ExplicitUrl = $env:HW_DOCS_URL

# Parse optional leading -u / --url flag
while ($argList.Count -gt 0) {
    $first = $argList[0]
    if ($first -eq "-u" -or $first -eq "--url") {
        if ($argList.Count -lt 2) { Fail "Missing value for $first" }
        $ExplicitUrl = $argList[1]
        $argList.RemoveRange(0, 2)
    } elseif ($first.StartsWith("--url=")) {
        $ExplicitUrl = $first.Substring(6)
        $argList.RemoveAt(0)
    } else {
        break
    }
}

function Resolve-BaseUrl {
    if ($ExplicitUrl -and $ExplicitUrl.Trim()) {
        return $ExplicitUrl.Trim().TrimEnd("/")
    }
    $candidates = @()
    if ($env:HW_DOCS_URLS) {
        $candidates = $env:HW_DOCS_URLS.Split(",") | ForEach-Object { $_.Trim().TrimEnd("/") } | Where-Object { $_ }
    }
    if (-not $candidates -or $candidates.Count -eq 0) {
        $candidates = @("http://127.0.0.1:8091")
    }
    foreach ($u in $candidates) {
        try {
            $null = Invoke-RestMethod -Uri "$u/health" -TimeoutSec 2 -Method Get
            return $u
        } catch {
            # try next candidate
        }
    }
    Fail "Cannot reach hw-docs server (tried: $($candidates -join ', ')). Set HW_DOCS_URL or pass --url."
}

if ($argList.Count -eq 0) {
    Show-Usage
    exit 0
}

$cmd = $argList[0]
$rest = @()
if ($argList.Count -gt 1) {
    $rest = $argList.GetRange(1, $argList.Count - 1).ToArray()
}

switch ($cmd) {
    { $_ -in @("-h", "--help", "help") } {
        Show-Usage
        exit 0
    }
    "health" {
        $u = Resolve-BaseUrl
        Write-Output "Endpoint: $u"
        (Invoke-RestMethod -Uri "$u/health" -Method Get) | ConvertTo-Json -Depth 10
    }
    "catalog" {
        $u = Resolve-BaseUrl
        $uri = "$u/api/catalog"
        if ($rest.Count -ge 1 -and $rest[0]) {
            $uri += "?category=$([Uri]::EscapeDataString($rest[0]))"
        }
        (Invoke-RestMethod -Uri $uri -Method Get) | ConvertTo-Json -Depth 10
    }
    "card" {
        if ($rest.Count -lt 1) { Fail "Please provide a device slug (e.g. esp32-s3-wroom-1)" }
        $u = Resolve-BaseUrl
        $dev = [Uri]::EscapeDataString($rest[0])
        $resp = Invoke-RestMethod -Uri "$u/api/card/$dev" -Method Get
        $md = if ($resp.readme_md) { $resp.readme_md } elseif ($resp.markdown) { $resp.markdown } else { $null }
        if ($md) {
            Write-Output $md
        } else {
            $resp | ConvertTo-Json -Depth 10
        }
    }
    "search" {
        if ($rest.Count -lt 1) { Fail "Please provide a search query" }
        $q = $rest[0]
        $dev = ""
        $cat = ""
        $limit = 10
        $i = 1
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-d", "--device") } { $dev = $rest[$i + 1]; $i += 2 }
                { $_ -in @("-c", "--category") } { $cat = $rest[$i + 1]; $i += 2 }
                { $_ -in @("-n", "--limit") } { $limit = [int]$rest[$i + 1]; $i += 2 }
                default { Fail "Unknown option: $($rest[$i])" }
            }
        }
        $u = Resolve-BaseUrl
        $qs = "q=$([Uri]::EscapeDataString($q))&limit=$limit"
        if ($dev) { $qs += "&device=$([Uri]::EscapeDataString($dev))" }
        if ($cat) { $qs += "&category=$([Uri]::EscapeDataString($cat))" }
        (Invoke-RestMethod -Uri "$u/api/search?$qs" -Method Get) | ConvertTo-Json -Depth 10
    }
    "pages" {
        if ($rest.Count -lt 2) { Fail "Usage: hw-doc pages <doc_id> <start_page> [end_page]" }
        $docId = [Uri]::EscapeDataString($rest[0])
        $start = [int]$rest[1]
        $end = if ($rest.Count -ge 3) { [int]$rest[2] } else { $start }
        $u = Resolve-BaseUrl
        $resp = Invoke-RestMethod -Uri "$u/api/doc/$docId/pages?start=$start&end=$end" -Method Get
        if ($resp.pages) {
            foreach ($p in $resp.pages) {
                Write-Output "===== Page $($p.page) ====="
                $txt = if ($null -ne $p.content) { $p.content } else { $p.text }
                Write-Output $txt
            }
        } else {
            $resp | ConvertTo-Json -Depth 10
        }
    }
    "ingest" {
        $u = Resolve-BaseUrl
        $rescan = ($rest -contains "--all")
        $body = (@{ rescan_all = $rescan } | ConvertTo-Json -Compress)
        (Invoke-RestMethod -Uri "$u/api/ingest" -Method Post -ContentType "application/json" -Body $body) | ConvertTo-Json -Depth 10
    }
    "push" {
        if ($rest.Count -lt 1) { Fail "Please provide at least one file or directory path" }
        $hintCat = ""
        $hintDev = ""
        $targets = @()
        $i = 0
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-c", "--category") } { $hintCat = $rest[$i + 1]; $i += 2 }
                { $_ -in @("-d", "--device") } { $hintDev = $rest[$i + 1]; $i += 2 }
                default { $targets += $rest[$i]; $i += 1 }
            }
        }
        $allowed = @(".pdf", ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".csv", ".zip")
        $files = [System.Collections.Generic.List[string]]::new()
        foreach ($t in $targets) {
            if (Test-Path -LiteralPath $t -PathType Leaf) {
                $files.Add((Resolve-Path -LiteralPath $t).Path)
            } elseif (Test-Path -LiteralPath $t -PathType Container) {
                Get-ChildItem -LiteralPath $t -Recurse -File | ForEach-Object {
                    if ($_.Name.StartsWith(".")) { return }
                    if ($_.FullName -match '(\\|/)(\.git|node_modules|__pycache__)(\\|/)') { return }
                    if ($allowed -contains $_.Extension.ToLowerInvariant()) {
                        $files.Add($_.FullName)
                    }
                }
            } else {
                Write-Warning "Skipping missing path: $t"
            }
        }
        if ($files.Count -eq 0) {
            Fail "No supported files found (pdf/md/txt/png/jpg/webp/csv/zip)."
        }

        $u = Resolve-BaseUrl
        Write-Output "Uploading $($files.Count) file(s) to $u ..."
        Add-Type -AssemblyName System.Net.Http
        $http = [System.Net.Http.HttpClient]::new()
        $http.Timeout = [TimeSpan]::FromSeconds(90)

        $ok = 0; $dup = 0; $fail = 0
        try {
            for ($idx = 0; $idx -lt $files.Count; $idx++) {
                $f = $files[$idx]
                $fname = [System.IO.Path]::GetFileName($f)
                $mp = [System.Net.Http.MultipartFormDataContent]::new()
                $fs = $null
                try {
                    $fs = [System.IO.File]::OpenRead($f)
                    $sc = [System.Net.Http.StreamContent]::new($fs)
                    $mp.Add($sc, "file", $fname)
                    if ($hintCat) { $mp.Add([System.Net.Http.StringContent]::new($hintCat), "hint_category") }
                    if ($hintDev) { $mp.Add([System.Net.Http.StringContent]::new($hintDev), "hint_device") }
                    $respMsg = $http.PostAsync("$u/api/upload", $mp).GetAwaiter().GetResult()
                    $raw = $respMsg.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                    if (-not $respMsg.IsSuccessStatusCode) {
                        throw "HTTP $([int]$respMsg.StatusCode): $raw"
                    }
                    $parsed = $raw | ConvertFrom-Json
                    $items = if ($parsed.results) { $parsed.results } else { @($parsed) }
                    foreach ($it in $items) {
                        if ($it.duplicate) {
                            $dup++
                            $existing = if ($it.rel_path) { $it.rel_path } else { "$($it.category)/$($it.device)/$($it.filename)" }
                            Write-Output "[$($idx + 1)/$($files.Count)] DUPLICATE: $fname -> $existing"
                        } elseif ($it.status -eq "skipped") {
                            Write-Output "[$($idx + 1)/$($files.Count)] SKIPPED: $fname ($($it.reason))"
                        } else {
                            $ok++
                            Write-Output "[$($idx + 1)/$($files.Count)] INGESTED: $fname -> $($it.category)/$($it.device)/$($it.filename)"
                        }
                    }
                } catch {
                    $fail++
                    Write-Warning "[$($idx + 1)/$($files.Count)] FAILED: $f ($($_.Exception.Message))"
                } finally {
                    if ($fs) { $fs.Dispose() }
                    $mp.Dispose()
                }
            }
        } finally {
            $http.Dispose()
        }
        Write-Output "`nDone: ingested=$ok, duplicates=$dup, failed=$fail. Web UI: $u/"
    }
    default {
        Fail "Unknown command: $cmd (run 'hw-doc --help' for usage)"
    }
}
