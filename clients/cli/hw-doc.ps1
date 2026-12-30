<#
.SYNOPSIS
    hw-doc v2.0 -- Hardware Datasheet & Dev-Board Hub CLI for Windows PowerShell 5.1 / 7+.
.DESCRIPTION
    Pure 7-bit ASCII script (immune to Windows PowerShell 5.1 CP936 / missing-BOM issues).
    Parses raw $args directly without CmdletBinding so short flags (-d, -p, -r, -c, -n, -l, -q)
    never collide with PowerShell CommonParameters (-Debug, -PipelineVariable, etc.).
    Configure server via -u/--url, $env:HW_DOCS_URL, or comma-separated $env:HW_DOCS_URLS.
    Configure optional Bearer token via -t/--token, $env:HW_DOCS_TOKEN, $env:MCP_AUTH_TOKEN,
    or ~/.config/fnos-tools/tokens.env (MCP_AUTH_TOKEN=...).
    Default fallback: http://127.0.0.1:8091
#>

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Net.Http

function Show-Usage {
@"
hw-doc v2.0 -- Hardware Datasheet & Dev-Board Hub CLI (Windows PowerShell)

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
  HW_DOCS_TOKEN  Optional Bearer token (falls back to MCP_AUTH_TOKEN, then ~/.config/fnos-tools/tokens.env)
"@
}

function Fail([string]$Message) {
    [Console]::Error.WriteLine("Error: $Message")
    exit 1
}

$argList = New-Object 'System.Collections.Generic.List[string]'
foreach ($a in $args) {
    if ($null -ne $a) {
        [void]$argList.Add([string]$a)
    }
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

function Read-TokenFile([string]$Key) {
    $tokFile = Join-Path $HOME ".config/fnos-tools/tokens.env"
    if (-not (Test-Path -LiteralPath $tokFile -PathType Leaf)) {
        return ""
    }
    try {
        foreach ($raw in (Get-Content -LiteralPath $tokFile -Encoding UTF8 -ErrorAction Stop)) {
            $line = $raw.Trim()
            if (-not $line -or $line.StartsWith("#")) { continue }
            if ($line.StartsWith("export ")) { $line = $line.Substring(7).Trim() }
            $eq = $line.IndexOf("=")
            if ($eq -lt 1) { continue }
            $k = $line.Substring(0, $eq).Trim()
            if ($k -eq $Key) {
                $v = $line.Substring($eq + 1).Trim()
                if ($v.Length -ge 2 -and (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'")))) {
                    $v = $v.Substring(1, $v.Length - 2)
                }
                return $v
            }
        }
    } catch {
        return ""
    }
    return ""
}

if ($AuthToken -and $AuthToken.Trim()) {
    $AuthToken = $AuthToken.Trim()
} else {
    $AuthToken = (Read-TokenFile "MCP_AUTH_TOKEN").Trim()
}

function Invoke-HwDocsJson {
    param(
        [string]$Uri,
        [string]$Method = "GET",
        [string]$JsonBody = "",
        [int]$TimeoutSec = 30
    )
    $client = New-Object System.Net.Http.HttpClient
    $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
    try {
        if ($AuthToken) {
            $client.DefaultRequestHeaders.Authorization = New-Object System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", $AuthToken)
        }
        $httpMethod = New-Object System.Net.Http.HttpMethod($Method.ToUpperInvariant())
        $req = New-Object System.Net.Http.HttpRequestMessage($httpMethod, $Uri)
        try {
            if ($JsonBody) {
                $req.Content = New-Object System.Net.Http.StringContent($JsonBody, [System.Text.Encoding]::UTF8, "application/json")
            }
            $resp = $client.SendAsync($req).GetAwaiter().GetResult()
            try {
                $bytes = $resp.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
                $rawText = [System.Text.Encoding]::UTF8.GetString($bytes)
                if (-not $resp.IsSuccessStatusCode) {
                    throw "HTTP $([int]$resp.StatusCode): $rawText"
                }
                if (-not $rawText -or -not $rawText.Trim()) {
                    return $null
                }
                return ($rawText | ConvertFrom-Json)
            } finally {
                if ($resp) { $resp.Dispose() }
            }
        } finally {
            $req.Dispose()
        }
    } finally {
        $client.Dispose()
    }
}

function Resolve-BaseUrl {
    if ($ExplicitUrl -and $ExplicitUrl.Trim()) {
        return $ExplicitUrl.Trim().TrimEnd("/")
    }
    $candidates = @()
    if ($env:HW_DOCS_URLS) {
        $candidates = @($env:HW_DOCS_URLS.Split(",") | ForEach-Object { $_.Trim().TrimEnd("/") } | Where-Object { $_ })
    }
    if (-not $candidates -or $candidates.Count -eq 0) {
        $candidates = @("http://127.0.0.1:8091")
    }
    foreach ($u in $candidates) {
        try {
            $null = Invoke-HwDocsJson -Uri "$u/health" -Method "GET" -TimeoutSec 2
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

$DocListHeading = "## " + [regex]::Unescape('\u6587\u6863\u6e05\u5355')
$EmDash = [string][char]0x2014

switch ($cmd) {
    { $_ -in @("-h", "--help", "help") } {
        Show-Usage
        exit 0
    }
    "health" {
        $u = Resolve-BaseUrl
        Write-Output "Endpoint: $u"
        (Invoke-HwDocsJson -Uri "$u/health" -Method "GET") | ConvertTo-Json -Depth 10
    }
    "catalog" {
        $u = Resolve-BaseUrl
        $uri = "$u/api/catalog"
        if ($rest.Count -ge 1 -and $rest[0]) {
            $uri += "?category=$([Uri]::EscapeDataString($rest[0]))"
        }
        (Invoke-HwDocsJson -Uri $uri -Method "GET") | ConvertTo-Json -Depth 10
    }
    "card" {
        if ($rest.Count -lt 1 -or -not $rest[0]) { Fail "Please provide a device slug (e.g. esp32-s3-wroom-1)" }
        $u = Resolve-BaseUrl
        $dev = [Uri]::EscapeDataString($rest[0])
        $resp = Invoke-HwDocsJson -Uri "$u/api/card/$dev" -Method "GET"
        $md = if ($resp.readme_md) { [string]$resp.readme_md } elseif ($resp.markdown) { [string]$resp.markdown } else { $null }
        if ($md) {
            Write-Output $md
            if ($resp.docs -and (-not $md.Contains($DocListHeading))) {
                Write-Output "`n--- Documents ---"
                foreach ($doc in @($resp.docs)) {
                    $pgs = if ($null -ne $doc.total_pages) { $doc.total_pages } else { "?" }
                    Write-Output "- $($doc.doc_id) | $($doc.filename) ($pgs pages)"
                }
            }
        } else {
            $resp | ConvertTo-Json -Depth 10
        }
    }
    "toc" {
        if ($rest.Count -lt 1 -or -not $rest[0]) { Fail "Usage: hw-doc toc <doc_id> [-l|--max-level <N>] [-p|--parent <node_id>] [--json]" }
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
        $resp = Invoke-HwDocsJson -Uri "$u/api/doc/$docId/toc$qs" -Method "GET"
        if ($rawJson) {
            $resp | ConvertTo-Json -Depth 10
        } else {
            Write-Output "Document: $($resp.filename) ($($resp.doc_id)) | Device: $($resp.device) | Pages: $($resp.total_pages)"
            Write-Output "TOC Nodes: showing $($resp.returned_nodes) of $($resp.total_toc_nodes)"
            Write-Output ("-" * 72)
            foreach ($n in @($resp.nodes)) {
                if ($null -eq $n) { continue }
                $lvl = [Math]::Max(0, [int]$n.level - 1)
                $indent = "  " * $lvl
                $span = if ($n.start_page -eq $n.end_page) { "p.$($n.start_page)" } else { "p.$($n.start_page)-$($n.end_page)" }
                $tbl = if ($n.has_tables) { " [tables]" } else { "" }
                Write-Output ("{0}[{1}] {2,-10} {3}{4}" -f $indent, $n.node_id, $span, $n.title, $tbl)
            }
        }
    }
    { $_ -in @("registers", "regs") } {
        if ($rest.Count -lt 1 -or -not $rest[0]) { Fail "Usage: hw-doc registers <device> [-p|--peripheral <name>] [-r|--register <name>] [-q|--query <kw>] [-n <limit>] [--json]" }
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
        $resp = Invoke-HwDocsJson -Uri "$u/api/registers?$qs" -Method "GET"
        $regItems = @($resp.registers | Where-Object { $null -ne $_ })
        if ($rawJson) {
            $resp | ConvertTo-Json -Depth 10
        } elseif ($regItems.Count -eq 0) {
            $periphItems = @($resp.peripherals | Where-Object { $null -ne $_ })
            if ($periphItems.Count -gt 0) {
                Write-Output "No matching registers; indexed SVD peripherals for $($resp.device):"
                foreach ($p in $periphItems) {
                    Write-Output "  - $($p.peripheral): base=$($p.base_address) ($($p.register_count) registers)"
                }
            } else {
                Write-Output "No SVD registers found for device '$($resp.device)' (matched=0)."
            }
        } else {
            Write-Output "Device: $($resp.device) | Matched SVD Registers: $($resp.count)"
            Write-Output ("-" * 78)
            foreach ($r in $regItems) {
                Write-Output "$($r.peripheral).$($r.reg_name) @ $($r.abs_address) (offset $($r.address_offset), $($r.size_bits)b, $($r.access), reset=$($r.reset_value))"
                if ($r.description) {
                    Write-Output "  Desc: $($r.description)"
                }
                foreach ($f in @($r.fields)) {
                    if ($null -eq $f) { continue }
                    $fdesc = if ($f.description) { " $EmDash $($f.description)" } else { "" }
                    Write-Output ("    {0,-8} {1,-18} ({2}){3}" -f $f.bits, $f.name, $f.access, $fdesc)
                }
            }
        }
    }
    "search" {
        if ($rest.Count -lt 1 -or -not $rest[0]) { Fail "Please provide a search query" }
        $q = $rest[0]
        $dev = ""
        $cat = ""
        $dtype = ""
        $ver = ""
        $limit = 10
        $i = 1
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-d", "--device") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $dev = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-c", "--category") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $cat = $rest[$i + 1]; $i += 2
                }
                "--type" {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $dtype = $rest[$i + 1]; $i += 2
                }
                "--version" {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $ver = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-n", "--limit") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $limit = [int]$rest[$i + 1]; $i += 2
                }
                default { Fail "Unknown option: $($rest[$i])" }
            }
        }
        $u = Resolve-BaseUrl
        $qs = "q=$([Uri]::EscapeDataString($q))&limit=$limit"
        if ($dev) { $qs += "&device=$([Uri]::EscapeDataString($dev))" }
        if ($cat) { $qs += "&category=$([Uri]::EscapeDataString($cat))" }
        if ($dtype) { $qs += "&doc_type=$([Uri]::EscapeDataString($dtype))" }
        if ($ver) { $qs += "&version=$([Uri]::EscapeDataString($ver))" }
        (Invoke-HwDocsJson -Uri "$u/api/search?$qs" -Method "GET") | ConvertTo-Json -Depth 10
    }
    "pages" {
        if ($rest.Count -lt 2) { Fail "Usage: hw-doc pages <doc_id> <start_page> [end_page]" }
        $docId = [Uri]::EscapeDataString($rest[0])
        $start = [int]$rest[1]
        $end = if ($rest.Count -ge 3) { [int]$rest[2] } else { $start }
        $u = Resolve-BaseUrl
        $resp = Invoke-HwDocsJson -Uri "$u/api/doc/$docId/pages?start=$start&end=$end" -Method "GET"
        if ($null -ne $resp.pages) {
            foreach ($p in @($resp.pages)) {
                if ($null -eq $p) { continue }
                $sec = if ($p.section) { " [$($p.section)]" } else { "" }
                Write-Output "===== Page $($p.page)$sec ====="
                $txt = if ($null -ne $p.content) { $p.content } else { $p.text }
                Write-Output $txt
            }
            if ($resp.errata_warnings) {
                foreach ($ew in @($resp.errata_warnings)) {
                    if ($null -eq $ew) { continue }
                    $periphs = (@($ew.matched_peripherals) -join ",")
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
        (Invoke-HwDocsJson -Uri "$u/api/ingest" -Method "POST" -JsonBody $body -TimeoutSec 120) | ConvertTo-Json -Depth 10
    }
    "push" {
        if ($rest.Count -lt 1) { Fail "Please provide at least one file or directory path" }
        $hintCat = ""
        $hintDev = ""
        $targets = @()
        $i = 0
        while ($i -lt $rest.Count) {
            switch ($rest[$i]) {
                { $_ -in @("-c", "--category") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $hintCat = $rest[$i + 1]; $i += 2
                }
                { $_ -in @("-d", "--device") } {
                    if ($i + 1 -ge $rest.Count) { Fail "Missing value for $($rest[$i])" }
                    $hintDev = $rest[$i + 1]; $i += 2
                }
                default { $targets += $rest[$i]; $i += 1 }
            }
        }
        if ($targets.Count -eq 0) { Fail "Please provide at least one file or directory path" }
        $allowed = @(
            ".pdf", ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp",
            ".csv", ".svd", ".kicad_sch", ".kicad_sym", ".zip"
        )
        $files = New-Object 'System.Collections.Generic.List[string]'
        foreach ($t in $targets) {
            if (Test-Path -LiteralPath $t -PathType Leaf) {
                [void]$files.Add((Resolve-Path -LiteralPath $t).Path)
            } elseif (Test-Path -LiteralPath $t -PathType Container) {
                Get-ChildItem -LiteralPath $t -Recurse -File | ForEach-Object {
                    if ($_.Name.StartsWith(".")) { return }
                    if ($_.FullName -match '(\\|/)(\.git|node_modules|__pycache__)(\\|/)') { return }
                    if ($allowed -contains $_.Extension.ToLowerInvariant()) {
                        [void]$files.Add($_.FullName)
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
        $http = New-Object System.Net.Http.HttpClient
        $http.Timeout = [TimeSpan]::FromSeconds(90)
        if ($AuthToken) {
            $http.DefaultRequestHeaders.Authorization = New-Object System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", $AuthToken)
        }

        $ok = 0; $dup = 0; $fail = 0
        try {
            for ($idx = 0; $idx -lt $files.Count; $idx++) {
                $f = $files[$idx]
                $fname = [System.IO.Path]::GetFileName($f)
                $safeFname = $fname -replace '"', '_'
                $mp = New-Object System.Net.Http.MultipartFormDataContent
                $fs = $null
                try {
                    $fs = [System.IO.File]::OpenRead($f)
                    $sc = New-Object System.Net.Http.StreamContent($fs)
                    $sc.Headers.ContentType = New-Object System.Net.Http.Headers.MediaTypeHeaderValue("application/octet-stream")
                    $fileCd = New-Object System.Net.Http.Headers.ContentDispositionHeaderValue("form-data")
                    $fileCd.Name = '"file"'
                    $fileCd.FileName = '"' + $safeFname + '"'
                    $sc.Headers.ContentDisposition = $fileCd
                    $mp.Add($sc)

                    if ($hintCat) {
                        $hc = New-Object System.Net.Http.StringContent($hintCat, [System.Text.Encoding]::UTF8)
                        $hcCd = New-Object System.Net.Http.Headers.ContentDispositionHeaderValue("form-data")
                        $hcCd.Name = '"hint_category"'
                        $hc.Headers.ContentDisposition = $hcCd
                        $mp.Add($hc)
                    }
                    if ($hintDev) {
                        $hd = New-Object System.Net.Http.StringContent($hintDev, [System.Text.Encoding]::UTF8)
                        $hdCd = New-Object System.Net.Http.Headers.ContentDispositionHeaderValue("form-data")
                        $hdCd.Name = '"hint_device"'
                        $hd.Headers.ContentDisposition = $hdCd
                        $mp.Add($hd)
                    }

                    $respMsg = $http.PostAsync("$u/api/upload", $mp).GetAwaiter().GetResult()
                    try {
                        $respBytes = $respMsg.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
                        $raw = [System.Text.Encoding]::UTF8.GetString($respBytes)
                        if (-not $respMsg.IsSuccessStatusCode) {
                            throw "HTTP $([int]$respMsg.StatusCode): $raw"
                        }
                        $parsed = $raw | ConvertFrom-Json
                        $items = if ($parsed.results) { @($parsed.results) } else { @($parsed) }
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
                    } finally {
                        if ($respMsg) { $respMsg.Dispose() }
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
