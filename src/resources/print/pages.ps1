param(
  [Parameter(Mandatory = $true)][string]$Config
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

# 回给调用方的打印机名可能是中文（「发送至 OneNote 2010」），
# 不显式设 UTF-8 会被父进程按 ANSI 解成乱码，用户看到的报错就成了问号
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# 参数走 JSON：-File 模式不认数组参数，页面列表只能这样传
$cfg = Get-Content -LiteralPath $Config -Raw -Encoding UTF8 | ConvertFrom-Json
$printer = [string]$cfg.printer
$pages = @($cfg.pages)
$outFile = [string]$cfg.outFile
$copies = [int]$cfg.copies
$duplex = [string]$cfg.duplex
$paper = [string]$cfg.paper

$doc = New-Object System.Drawing.Printing.PrintDocument
$doc.PrinterSettings.PrinterName = $printer
if (-not $doc.PrinterSettings.IsValid) {
  Write-Output "ERROR|printer_not_found|$printer"
  exit 3
}

if ($copies -gt 1) { $doc.PrinterSettings.Copies = [int16]$copies }
if ($outFile -ne '') {
  # 虚拟打印机（Microsoft Print to PDF / XPS）：写文件，不弹另存为
  $doc.PrinterSettings.PrintToFile = $true
  $doc.PrinterSettings.PrintFileName = $outFile
}
if ($duplex -eq 'long') {
  $doc.PrinterSettings.Duplex = [System.Drawing.Printing.Duplex]::Vertical
} elseif ($duplex -eq 'short') {
  $doc.PrinterSettings.Duplex = [System.Drawing.Printing.Duplex]::Horizontal
} elseif ($duplex -eq 'simplex') {
  $doc.PrinterSettings.Duplex = [System.Drawing.Printing.Duplex]::Simplex
}
if ($paper -ne '') {
  $match = $null
  foreach ($size in $doc.PrinterSettings.PaperSizes) {
    if ($size.PaperName -eq $paper) { $match = $size; break }
  }
  if ($match -ne $null) { $doc.DefaultPageSettings.PaperSize = $match }
}
# 页边距交给纸面：源页已经带着自己的白边，再让驱动加一圈只会缩小内容
$doc.DefaultPageSettings.Margins = New-Object System.Drawing.Printing.Margins(0, 0, 0, 0)

$script:index = 0
$doc.add_PrintPage({
  param($sender, $e)
  if ($script:index -ge $pages.Count) { $e.Cancel = $true; return }
  $img = [System.Drawing.Image]::FromFile($pages[$script:index])
  try {
    $b = $e.PageBounds
    # 等比缩放进纸面并居中：直接拉满会把 A4 之外的页面拉变形
    $scale = [Math]::Min($b.Width / $img.Width, $b.Height / $img.Height)
    $w = $img.Width * $scale
    $h = $img.Height * $scale
    $x = $b.X + ($b.Width - $w) / 2
    $y = $b.Y + ($b.Height - $h) / 2
    $e.Graphics.DrawImage($img, $x, $y, $w, $h)
  } finally {
    $img.Dispose()
  }
  $script:index++
  $e.HasMorePages = ($script:index -lt $pages.Count)
})

$doc.Print()
Write-Output "OK|printed|$($script:index)"
