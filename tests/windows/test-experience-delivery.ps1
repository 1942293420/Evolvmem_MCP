param([Parameter(Mandatory=$true)][string]$ClientPath)
$ErrorActionPreference='Stop'
$previousHome=$env:EVOLVMEM_CLIENT_HOME
$fixture=Join-Path ([IO.Path]::GetTempPath()) ('evolvmem-delivery-'+[Guid]::NewGuid().ToString('N'))
function Assert($condition,$message){if(-not $condition){throw $message}}
try {
    [void][IO.Directory]::CreateDirectory($fixture)
    $env:EVOLVMEM_CLIENT_HOME=$fixture
    [IO.File]::WriteAllText((Join-Path $fixture 'config.json'),'{"url":"http://localhost","expected_user":"fixture","projects":{},"token_env_var":"UNUSED","device_id":"fixture"}')
    [Console]::SetIn((New-Object IO.StringReader('{}')))
    . $ClientPath -Action snapshot
    $config=Get-Config
    $script:MaxContextChars=420
    $large=[pscustomobject]@{delivery_id=[guid]::NewGuid().ToString();summary=('a'*500)}
    $small=[pscustomobject]@{delivery_id=[guid]::NewGuid().ToString();summary='complete note'}
    $queue=Join-Path $fixture 'experience-deliveries'
    function Emit($surface,$results) {
        $out=@{hookSpecificOutput=@{additionalContext='other context'}}
        $writer=New-Object IO.StringWriter
        $prior=[Console]::Out
        try {[Console]::SetOut($writer);Write-ExperienceHookOutput $config $out ([pscustomobject]@{results=@($results)}) 'test-session' $surface}
        finally {[Console]::SetOut($prior)}
        return ($writer.ToString() | ConvertFrom-Json).hookSpecificOutput
    }
    $never=Emit 'prompt-submit' @($large)
    Assert ($never.additionalContext -ceq 'other context' -and -not [IO.Directory]::Exists($queue)) 'Omitted entry must have no receipt'
    foreach ($surface in @('prompt-submit','session-start')) {
        $outputRecord=Emit $surface @($large,$small)
        Assert ($outputRecord.additionalContext.StartsWith('other context') -and $outputRecord.additionalContext.Contains($small.delivery_id) -and -not $outputRecord.additionalContext.Contains($large.delivery_id)) ("Wrong emitted notes: "+($outputRecord|ConvertTo-Json -Compress)+"; expected "+$small.delivery_id+"; host error "+[string]$Error[0])
        $expected=if($surface -eq 'session-start'){'SessionStart'}else{'UserPromptSubmit'}
        Assert ($outputRecord.hookEventName -ceq $expected) 'Wrong hook event'
        $notes=@(($outputRecord.additionalContext.Split([char]10)[-1] | ConvertFrom-Json))
        Assert ($notes.Count -eq 1 -and $notes[0].summary -ceq 'complete note') 'Partial JSON entry'
        $files=@([IO.Directory]::GetFiles($queue,'*.ready'))
        Assert ($files.Count -eq 1) 'Expected one ready receipt'
        $receipt=Read-JsonFile $files[0]
        Assert ($receipt.ack.delivery_ids.Count -eq 1 -and $receipt.ack.delivery_ids[0] -ceq $small.delivery_id -and $receipt.ack.surface -ceq $surface -and $receipt.ack.session_id -ceq 'test-session') 'Receipt does not match output'
        function Invoke-McpTool($Config,$Name,$Arguments){ throw 'offline fixture' }
        Sync-ExperienceDeliveries $config
        Assert ([IO.File]::Exists($files[0])) 'Offline receipt lost'
        function Invoke-McpTool($Config,$Name,$Arguments){
            Assert ($Name -ceq 'experience_delivery_confirm') 'Wrong tool'
            return @{confirmed=@($Arguments.delivery_ids).Count}
        }
        Sync-ExperienceDeliveries $config
        Assert (-not [IO.File]::Exists($files[0])) 'Confirmed receipt retained'
    }
    [Console]::WriteLine('PASS: whole entries, clipped entries, both hook events, offline retry and confirmed cleanup')
}
finally {
    $env:EVOLVMEM_CLIENT_HOME=$previousHome
    $target=[IO.Path]::GetFullPath($fixture)
    $base=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')+'\'
    if($target.StartsWith($base,[StringComparison]::OrdinalIgnoreCase) -and [IO.Path]::GetFileName($target) -like 'evolvmem-delivery-*'){
        Remove-Item -LiteralPath $target -Recurse -Force
    }
}
