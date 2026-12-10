param([Parameter(Mandatory=$true)][string]$Source, [Parameter(Mandatory=$true)][string]$Destination, [string]$PidFile)
$ErrorActionPreference = 'Stop'
$wordInstance = $null
$wordDocument = $null
$previousLinkSetting = $null
try {
    $existingWordPids = @([Diagnostics.Process]::GetProcessesByName('WINWORD') | ForEach-Object { $_.Id })
    $wordInstance = New-Object -ComObject Word.Application
    if ($PidFile) {
        $newInstances = @(Get-CimInstance Win32_Process -Filter "Name = 'WINWORD.EXE'" | Where-Object { $_.ProcessId -notin $existingWordPids -and $_.CommandLine -match '/Automation' })
        if ($newInstances.Count -eq 1) {
            [IO.File]::WriteAllText($PidFile, [string]$newInstances[0].ProcessId)
        }
    }
    $wordInstance.Visible = $false
    $wordInstance.DisplayAlerts = 0
    $wordInstance.AutomationSecurity = 3
    $previousLinkSetting = $wordInstance.Options.UpdateLinksAtOpen
    $wordInstance.Options.UpdateLinksAtOpen = $false
    # Open a temporary copy read-only. Supply an invalid password so protected
    # files fail instead of displaying a hidden password dialog.
    [string]$noPassword = 'Watermark-No-Password'
    $wordDocument = $wordInstance.Documents.Open([ref]$Source, [ref]$false, [ref]$true, [ref]$false, [ref]$noPassword, [ref]$noPassword, [ref]$false, [ref]$noPassword, [ref]$noPassword, [ref]0, [ref]1252, [ref]$false, [ref]$false, [ref]0, [ref]$true)
    $wordDocument.SaveAs2([ref]$Destination, [ref]12)
} finally {
    if ($null -ne $wordDocument) {
        $wordDocument.Close([ref]0)
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($wordDocument)
    }
    if ($null -ne $wordInstance) {
        if ($null -ne $previousLinkSetting) { $wordInstance.Options.UpdateLinksAtOpen = $previousLinkSetting }
        $wordInstance.Quit([ref]0)
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($wordInstance)
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}
