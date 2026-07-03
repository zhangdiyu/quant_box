<#
.SYNOPSIS
    注册/卸载 Windows 计划任务 QuantDailyPipeline（每日自动化流水线）。

.DESCRIPTION
    注册一个计划任务：周一至周五 17:00 运行 F:\quant\scripts\daily_pipeline.py
    （行情增量更新 → 重建Panel → 信号扫描 → 每日复盘 → 质量巡检 → 推送摘要）。

    本脚本供用户【手动运行】，运行时才执行 schtasks 注册，不会被其他模块自动调用。

    【前置条件】daily_pipeline.py 的第一步需要 AmazingData 登录环境变量。
    计划任务以当前用户身份运行，读取的是【用户级】环境变量，请先在任意
    命令行执行一次 setx（设置后新开的进程才能读到）：

        setx AD_USERNAME "你的账号"
        setx AD_PASSWORD "你的密码"
        setx AD_HOST     "服务器地址"
        setx AD_PORT     "端口"

    未设置 AD_* 时流水线第一步会失败，但后续步骤（重建panel/扫描/复盘等）仍会
    基于现有本地数据继续执行。

    推送配置（可选）：把 F:\quant\data\notify_config.example.json 复制为
    notify_config.json 并填入钉钉/企微/飞书 webhook 或 SMTP；不配置则静默跳过。

.PARAMETER Remove
    卸载计划任务（schtasks /Delete）。

.PARAMETER Time
    每日触发时间，默认 17:00。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File F:\quant\scripts\setup_schedule.ps1
    powershell -ExecutionPolicy Bypass -File F:\quant\scripts\setup_schedule.ps1 -Time 18:30
    powershell -ExecutionPolicy Bypass -File F:\quant\scripts\setup_schedule.ps1 -Remove
#>

param(
    [switch]$Remove,
    [string]$Time = "17:00"
)

$TaskName = "QuantDailyPipeline"
$Python   = "C:\Users\Admin\scoop\apps\python\current\python.exe"
$Script   = "F:\quant\scripts\daily_pipeline.py"

if ($Remove) {
    Write-Host "正在卸载计划任务 $TaskName ..."
    schtasks /Delete /TN $TaskName /F
    if ($LASTEXITCODE -eq 0) {
        Write-Host "已卸载。"
    } else {
        Write-Warning "卸载失败（任务可能不存在），schtasks 退出码 $LASTEXITCODE"
    }
    exit $LASTEXITCODE
}

if (-not (Test-Path $Python)) {
    Write-Warning "未找到 Python 解释器：$Python（请修改脚本顶部 `$Python 变量）"
}
if (-not (Test-Path $Script)) {
    Write-Warning "未找到流水线脚本：$Script"
}

# schtasks /TR 需要整条命令为一个参数，可执行文件与脚本路径各自带引号
$TaskRun = "`"$Python`" `"$Script`""

Write-Host "正在注册计划任务 $TaskName（周一至五 $Time）..."
Write-Host "  命令：$TaskRun"

schtasks /Create /TN $TaskName /TR $TaskRun /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST $Time /F

if ($LASTEXITCODE -eq 0) {
    Write-Host ""
    Write-Host "注册成功。常用操作："
    Write-Host "  查看任务：schtasks /Query  /TN $TaskName /V /FO LIST"
    Write-Host "  手动触发：schtasks /Run    /TN $TaskName"
    Write-Host "  卸载任务：powershell -ExecutionPolicy Bypass -File $PSCommandPath -Remove"
    Write-Host ""
    Write-Host "提醒：若尚未设置 AD_* 用户级环境变量（setx，见脚本头部注释），"
    Write-Host "流水线第一步(行情更新)会失败，其余步骤仍基于本地数据执行。"
} else {
    Write-Warning "注册失败，schtasks 退出码 $LASTEXITCODE（可尝试以管理员身份运行）"
}
exit $LASTEXITCODE
