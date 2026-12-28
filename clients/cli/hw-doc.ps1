<#
.SYNOPSIS
    hw-doc v2.0 — Hardware Datasheet & Dev-Board Hub CLI for Windows PowerShell.
.DESCRIPTION
    Configure server via -u/--url, $env:HW_DOCS_URL, or comma-separated $env:HW_DOCS_URLS.
    Configure optional Bearer token via -t/--token, $env:HW_DOCS_TOKEN, or $env:MCP_AUTH_TOKEN.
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
hw-doc v2.0 — Hardware Datasheet & Dev-Board Hub CLI (Windows PowerShell)

Usage:
  hw-doc [-u|--url <http://host:8091>] [-t|--token <bearer_token>] <command> [args...]

Commands:
  search <query> [-d <device>] [-c <category>] [--type <doc_type>] [--version <ver>] [-n <limit>]
      Hybrid Contextual BM25 + Trigram search; returns doc_id, page, section, snippet, and errata warnings.
  catalog [category]
      List all indexed devices and documents (L1 catalog).
  card <device>
      Display the L2 README.md quick-reference card for a device.
  toc <doc_id> [-l|--max-level <1..8>] [-p|--parent <node_id>] [--json]
      Display the untruncated hierarchical Table of Contents tree for a document.
  pages <doc_id> <start_page> [end_page]
      Read exact page text (max 8 pages per call) plus automatic same-device Silicon Errata warnings.
  registers <device> [-p|--peripheral <name>] [-r|--register <name>] [-q|--query <kw>] [-n <limit>] [--json]
      Query deterministic CMSIS-SVD register offsets, reset values, and bitfields (alias: regs).
  push <file_or_dir...> [-c|--category <cat>] [-d|--device <slug>]
      Batch-upload PDF/MD/TXT/CSV/SVD/KiCad(.kicad_sch,.kicad_sym)/image/ZIP files.
  ingest [--all]
      Trigger immediate 99-inbox/ scan (add --all to also rescan existing category dirs).
  health
      Check hw-docs server connectivity, capabilities, and stats.

Environment:
  HW_DOCS_URL    Single server URL (default: http://127.0.0.1:8091)
  HW_DOCS_URLS   Comma-separated failover URLs (e.g. http://host1:8091,http://host2:8091)
  HW_DOCS_TOKEN  Optional Bearer token (falls back to MCP_AUTH_TOKEN if set)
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
$AuthToken = if ($env:HW_DOCS_TOKEN) { $env:HW_DOCS_TOKEN } else { $env:MCP_AUTH_TOKEN }

# Parse optional leading -u/--url and -t/--token flags
while ($argList.Count -gt 0) {
    $first = $argList[0]
    if ($first -eq "-u" -or $first -eq "--url") {
        if ($argList.Count -lt 2) { Fail "Missing value for $first" }
        $ExplicitUrl = $argList[1]
        $argList.RemoveRange(0, 2)
    } elseif ($first.StartsWith("--url=")) {
        $ExplicitUrl = $first.Substring(6)
        $argList.RemoveAt(0)
    } elseif ($first -eq "-t" -or $first -eq "--token") {
        if ($argList.Count -lt 2) { Fail "Missing value for $first" }
        $AuthToken = $argList[1]
        $argList.RemoveRange(0, 2)
    } elseif ($first.StartsWith("--token=")) {
        $AuthToken = $first.Substring(8)
        $argList.RemoveAt(0)
    } else {
        break
    }
}

$ReqHeaders = @{}
if ($AuthToken -and $AuthToken.Trim()) {
    $AuthToken = $AuthToken.Trim()
    $ReqHeaders["Authorization"] = "Bearer $AuthToken"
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
            $null = Invoke-RestMethod -Uri "$u/health" -Headers $ReqHeaders -TimeoutSec 2 -Method Get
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
        (Invoke-RestMethod -Uri "$u/health" -Headers $ReqHeaders -Method Get) | ConvertTo-Json -Depth 10
    }
    "catalog" {
        $u = Resolve-BaseUrl
        $uri = "$u/api/catalog"
        if ($rest.Count -ge 1 -and $rest[0]) {
            $uri += "?category=$([Uri]::EscapeDataString($rest[0]))"
        }
        (Invoke-RestMethod -Uri $uri -Headers $ReqHeaders -Method Get) | ConvertTo-Json -Depth 10
    }
    "card" {
        if ($rest.Count -lt 1) { Fail "Please provide a device slug (e.g. esp32-s3-wroom-1)" }
        $u = Resolve-BaseUrl
        $dev = [Uri]::EscapeDataString($rest[0])
        $resp = Invoke-RestMethod -Uri "$u/api/card/$dev" -Headers $ReqHeaders -Method Get
        $md = if ($resp.readme_md) { $resp.readme_md } elseif ($resp.markdown) { $resp.markdown } else { $null }
        if ($md) {
            Write-Output $md
            if ($resp.docs -and ($md -notmatch "## 文档清单")) {
                Write-Output "`n--- Documents ---"
                foreach ($doc in $resp.docs) {
                    $pgs = if ($null -ne $doc.total_pages) { $doc.total_pages } else { "?" }
                    Write-Output "- $($doc.doc_id) | $($doc.filename) ($pgs pages)"
                }
            }
        } else {
            $resp | ConvertTo-Json -Depth 10
        }
    }
    "toc" {
        if ($rest.Count -lt 1) { Fail "Usage: hw-doc toc <doc_id> [-l|--max-level <N>] [-p|--parent <node_id>] [--json]" }
        $docId = [Uri]::EscapeDataString($rest[0])
        $maxLvl = ""
        $parentId = ""
        $rawJson = $false
        $i = 1
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-l", "--max-level") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $maxLvl = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-p", "--parent") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $parentId = $rest[$i + 1]; $i += 2
                }
                "--json" { $rawJson = $true; $i += 1 }
                default { Fail "Unknown option for toc: $($rest[$i])" }
            }
        }
        $u = Resolve-BaseUrl
        $qParts = @()
        if ($maxLvl) { $qParts += "max_level=$([Uri]::EscapeDataString($maxLvl))" }
        if ($parentId) { $qParts += "parent_id=$([Uri]::EscapeDataString($parentId))" }
        $qs = if ($qParts.Count -gt 0) { "?" + ($qParts -join "&") } else { "" }
        $resp = Invoke-RestMethod -Uri "$u/api/doc/$docId/toc$qs" -Headers $ReqHeaders -Method Get
        if ($rawJson) {
            $resp | ConvertTo-Json -Depth 10
        } else {
            Write-Output "Document: $($resp.filename) ($($resp.doc_id)) | Device: $($resp.device) | Pages: $($resp.total_pages)"
            Write-Output "TOC Nodes: showing $($resp.returned_nodes) of $($resp.total_toc_nodes)"
            Write-Output ("-" * 72)
            foreach ($n in $resp.nodes) {
                $lvl = [Math]::Max(0, [int]$n.level - 1)
                $indent = "  " * $lvl
                $span = if ($n.start_page -eq $n.end_page) { "p.$($n.start_page)" } else { "p.$($n.start_page)-$($n.end_page)" }
                $tbl = if ($n.has_tables) { " [tables]" } else { "" }
                Write-Output ("{0}[{1}] {2,-10} {3}{4}" -f $indent, $n.node_id, $span, $n.title, $tbl)
            }
        }
    }
    { $_ -in @("registers", "regs") } {
        if ($rest.Count -lt 1) { Fail "Usage: hw-doc registers <device> [-p|--peripheral <name>] [-r|--register <name>] [-q|--query <kw>] [-n <limit>] [--json]" }
        $dev = $rest[0]
        $periph = ""
        $reg = ""
        $q = ""
        $limit = 20
        $rawJson = $false
        $i = 1
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-p", "--peripheral") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $periph = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-r", "--register") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $reg = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-q", "--query") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $q = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-n", "--limit") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $limit = [int]$rest[$i + 1]; $i += 2
                }
                "--json" { $rawJson = $true; $i += 1 }
                default { Fail "Unknown option for registers: $($rest[$i])" }
            }
        }
        $u = Resolve-BaseUrl
        $qs = "device=$([Uri]::EscapeDataString($dev))&limit=$limit"
        if ($periph) { $qs += "&peripheral=$([Uri]::EscapeDataString($periph))" }
        if ($reg) { $qs += "&register=$([Uri]::EscapeDataString($reg))" }
        if ($q) { $qs += "&q=$([Uri]::EscapeDataString($q))" }
        $resp = Invoke-RestMethod -Uri "$u/api/registers?$qs" -Headers $ReqHeaders -Method Get
        if ($rawJson) {
            $resp | ConvertTo-Json -Depth 10
        } elseif (-not $resp.registers -or $resp.registers.Count -eq 0) {
            if ($resp.peripherals -and $resp.peripherals.Count -gt 0) {
                Write-Output "No matching registers; indexed SVD peripherals for $($resp.device):"
                foreach ($p in $resp.peripherals) {
                    Write-Output "  - $($p.peripheral): base=$($p.base_address) ($($p.register_count) registers)"
                }
            } else {
                Write-Output "No SVD registers found for device '$($resp.device)' (matched=0)."
            }
        } else {
            Write-Output "Device: $($resp.device) | Matched SVD Registers: $($resp.count)"
            Write-Output ("-" * 78)
            foreach ($r in $resp.registers) {
                Write-Output "$($r.peripheral).$($r.reg_name) @ $($r.abs_address) (offset $($r.address_offset), $($r.size_bits)b, $($r.access), reset=$($r.reset_value))"
                if ($r.description) {
                    Write-Output "  Desc: $($r.description)"
                }
                foreach ($f in $r.fields) {
                    $fdesc = if ($f.description) { " — $($f.description)" } else { "" }
                    Write-Output ("    {0,-8} {1,-18} ({2}){3}" -f $f.bits, $f.name, $f.access, $fdesc)
                }
            }
        }
    }
    "search" {
        if ($rest.Count -lt 1) { Fail "Please provide a search query" }
        $q = $rest[0]
        $dev = ""
        $cat = ""
        $dtype = ""
        $ver = ""
        $limit = 10
        $i = 1
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-d", "--device") } { $dev = $rest[$i + 1]; $i += 2 }
                { $_ -in @("-c", "--category") } { $cat = $rest[$i + 1]; $i += 2 }
                "--type" { $dtype = $rest[$i + 1]; $i += 2 }
                "--version" { $ver = $rest[$i + 1]; $i += 2 }
                { $_ -in @("-n", "--limit") } { $limit = [int]$rest[$i + 1]; $i += 2 }
                default { Fail "Unknown option: $($rest[$i])" }
            }
        }
        $u = Resolve-BaseUrl
        $qs = "q=$([Uri]::EscapeDataString($q))&limit=$limit"
        if ($dev) { $qs += "&device=$([Uri]::EscapeDataString($dev))" }
        if ($cat) { $qs += "&category=$([Uri]::EscapeDataString($cat))" }
        if ($dtype) { $qs += "&doc_type=$([Uri]::EscapeDataString($dtype))" }
        if ($ver) { $qs += "&version=$([Uri]::EscapeDataString($ver))" }
        (Invoke-RestMethod -Uri "$u/api/search?$qs" -Headers $ReqHeaders -Method Get) | ConvertTo-Json -Depth 10
    }
    "pages" {
        if ($rest.Count -lt 2) { Fail "Usage: hw-doc pages <doc_id> <start_page> [end_page]" }
        $docId = [Uri]::EscapeDataString($rest[0])
        $start = [int]$rest[1]
        $end = if ($rest.Count -ge 3) { [int]$rest[2] } else { $start }
        $u = Resolve-BaseUrl
        $resp = Invoke-RestMethod -Uri "$u/api/doc/$docId/pages?start=$start&end=$end" -Headers $ReqHeaders -Method Get
        if ($resp.pages) {
            foreach ($p in $resp.pages) {
                $sec = if ($p.section) { " [$($p.section)]" } else { "" }
                Write-Output "===== Page $($p.page)$sec ====="
                $txt = if ($null -ne $p.content) { $p.content } else { $p.text }
                Write-Output $txt
            }
            if ($resp.errata_warnings) {
                foreach ($ew in $resp.errata_warnings) {
                    $periphs = ($ew.matched_peripherals -join ",")
                    Write-Output "`n[ERRATA WARNING] $($ew.filename) p.$($ew.page) ($periphs): $($ew.warning_snippet)"
                }
            }
        } else {
            $resp | ConvertTo-Json -Depth 10
        }
    }
    "ingest" {
        $u = Resolve-BaseUrl
        $rescan = ($rest -contains "--all")
        $body = (@{ rescan_all = $rescan } | ConvertTo-Json -Compress)
        (Invoke-RestMethod -Uri "$u/api/ingest" -Headers $ReqHeaders -Method Post -ContentType "application/json" -Body $body) | ConvertTo-Json -Depth 10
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
        $allowed = @(
            ".pdf", ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp",
            ".csv", ".svd", ".kicad_sch", ".kicad_sym", ".zip"
        )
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
            Fail "No supported files found (pdf/md/txt/csv/svd/kicad_sch/kicad_sym/png/jpg/webp/zip)."
        }

        $u = Resolve-BaseUrl
        Write-Output "Uploading $($files.Count) file(s) to $u ..."
        Add-Type -AssemblyName System.Net.Http
        $http = [System.Net.Http.HttpClient]::new()
        $http.Timeout = [TimeSpan]::FromSeconds(90)
        if ($AuthToken) {
            $http.DefaultRequestHeaders.Authorization = [System.Net.Http.Headers.AuthenticationHeaderValue]::new("Bearer", $AuthToken)
        }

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
        if ($fail -gt 0 -and $ok -eq 0 -and $dup -eq 0) {
            exit 1
        }
    }
    default {
        Fail "Unknown command: $cmd (run 'hw-doc --help' for usage)"
    }
}
