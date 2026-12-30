param(
    [Parameter(Mandatory)] [string] $Readback,
    [Parameter(Mandatory)] [string] $Image
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$screen = Get-Content -Raw -Encoding utf8 -LiteralPath $Readback | ConvertFrom-Json
if ($screen.wsl -notin 1, 2 -or $screen.rows -lt 1 -or $screen.cols -lt 1 -or
    $screen.rows -gt 120 -or $screen.cols -gt 250 -or $screen.cells.Count -ne $screen.rows) {
    throw 'Invalid console readback'
}
$colors = @('#000000','#0037da','#13a10e','#3a96dd','#c50f1f','#881798','#c19c00','#cccccc',
    '#767676','#3b78ff','#16c60c','#61d6d6','#e74856','#b4009e','#f9f1a5','#f2f2f2')
$brushes = foreach ($color in $colors) {
    [System.Drawing.SolidBrush]::new([System.Drawing.ColorTranslator]::FromHtml($color))
}
$cellWidth = 9
$cellHeight = 18
$padding = 14
$header = 42
$width = [int]($screen.cols * $cellWidth + 2 * $padding)
$height = [int]($screen.rows * $cellHeight + $header + $padding)
$bmp = [System.Drawing.Bitmap]::new($width, $height)
$draw = [System.Drawing.Graphics]::FromImage($bmp)
$font = [System.Drawing.Font]::new('Consolas', 14, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
$format = ([System.Drawing.StringFormat]::GenericTypographic).Clone()
try {
    $draw.Clear([System.Drawing.Color]::FromArgb(20, 20, 20))
    $draw.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $draw.DrawString("Windows native SHH    |    WSL $($screen.wsl) console readback", $font, $brushes[15], $padding, 13)
    for ($y=0; $y -lt $screen.rows; $y++) {
        $row = $screen.cells[$y]
        if ($row.text.Length -ne $screen.cols -or $row.attributes.Count -ne $screen.cols) { throw 'Invalid console row' }
        for ($x=0; $x -lt $screen.cols; $x++) {
            $at = [int]$row.attributes[$x]
            $px = $padding + $x * $cellWidth
            $py = $header + $y * $cellHeight
            $draw.FillRectangle($brushes[($at -shr 4) -band 15], $px, $py, $cellWidth, $cellHeight)
            $char = $row.text.Substring($x, 1)
            if ($char -ne ' ') {
                $draw.DrawString($char, $font, $brushes[$at -band 15], [float]$px, [float]$py, $format)
            }
        }
    }
    $bmp.Save($Image, [System.Drawing.Imaging.ImageFormat]::Png)
} finally {
    $format.Dispose()
    $font.Dispose()
    $draw.Dispose()
    $bmp.Dispose()
    foreach ($brush in $brushes) { $brush.Dispose() }
}
