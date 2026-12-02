# Stu / Pro 数据库、共享快照与事务

日常修改优先按[离线提速](offline-performance.md)使用 `baseline` 一次生成快照、导出与指纹，`batch-edit` 合并控件/策略/配方修改，并用 `apply -Commit -ExportAfter <新目录>` 复用提交后的完整回读。源 SHA、字段前指纹、备份、固定白名单及全表核对保留；提交后重新只读打开验证实际文件。原有独立命令仍可用于专项核验。


## 结构

McgsStu MCS和McgsPro MCP均经同一PowerShell 7 / ACE连接层只读或排他处理。本项目Stu基线为12表：`Alarm`、`Data`、`DDEConnection`、`DDEConnectionPoint`、`SecurityGroup`、`SecurityUser`、`Stgy`、`System`、`Trigger`、`WndControl`、`WndDevice`、`WndUser`。其他项目应枚举实际表；未知表保持不动，仍纳入字段指纹。

`System`行键是`strName`，`Stgy`是`iStgyID`，`Trigger/WndUser/WndControl`是`iID`。只读全表指纹对所有字段使用类型+值哈希，二进制为`binary:长度:sha256`；账户表行键也哈希，不输出账号或口令值。

`inspect -Out`导出安全表及BLOB，敏感账户表和System权限/连接等记录仅在`fingerprints.json`中保留哈希。安全导出故意不等于完整数据库备份；完整原生工程快照保留原权限，应作为用户工程资料保管，不能嵌进通用技能包。

## 命令

在技能文件夹运行。参数中的盘符路径均是示例，请使用实际路径；每个输出必须是新路径。

```powershell
pwsh -NoProfile -File .\run.ps1 snapshot -Project 'D:\工程\当前.MCS' -Out 'D:\验收\最新快照.MCS' -RecipeRoot 'C:\McgsStu\Program\data\recipe'
pwsh -NoProfile -File .\run.ps1 inspect -Project 'D:\验收\最新快照.MCS' -Out 'D:\验收\基线'
pwsh -NoProfile -File .\run.ps1 fingerprints -Project 'D:\验收\最新快照.MCS' -Out 'D:\验收\before.json'
pwsh -NoProfile -File .\run.ps1 compare -Left 'D:\验收\before.json' -Right 'D:\验收\after.json'
& 'C:\本机Python\python.exe' -X utf8 .\scripts\native_tool.py audit --export 'D:\验收\基线'
```

`snapshot`使用`Open/Read/FileShare.ReadWrite|Delete`，校验复制前/后/副本SHA、大小和mtime。若附带配方根目录，逐文件保全并复核文件名集及最终哈希，产生`.snapshot.json`。这是稳定共享复制，跨工程与配方的原子事务快照并未保证；变化即报错，不能拿失败快照继续写。不要把正在被原厂改写的活文件当作固定基线。

### 设备窗口只读诊断

```powershell
pwsh -NoProfile -File .\run.ps1 device-inspect --source <工程.MCP或.MCS>
pwsh -NoProfile -File .\run.ps1 device-inspect --source <工程.MCP或.MCS> --channels-csv <新目录/channels.csv>
```

JSON 按 `WndDevice` 窗口记录列出原始 BLOB 和解封归档的 SHA-256。整表指纹 `wnd_device_table_sha256` 覆盖完整模式、索引与各列值，规范化排序后计算 SHA-256，保留重复行和列顺序。受支持的结构返回父子路径、原生类型、驱动身份和路径、已识别的属性及通道状态。只有已识别的通道表才提供准确计数和列值。未知窗口与未知设备通道分别列出，未知计数为 `null`，报告 `complete:false`。

CSV 包含窗口、设备完整路径和通道字段的列定义。当前实测归档的通道为空或尚未识别，导出只有列标题，未知通道保留在 JSON 诊断中。驱动路径按归档中的实测字段返回，无法取得时为 `null`。输出文件须放在新的输出目录内，目录的上一级须存在。CSV 使用统一的引号转义。Pro 已验证的在线设备操作按[原生工程入口](pro-native-engineering.md)的实际驱动范围执行。

### Stu 单一空串口父设备的波特率

`edit` 可在独立输出目录创建副本，将已识别的 Stu 通用串口父设备在 9600 与 19200 之间切换。规格使用本次 `device-inspect` 返回的源文件和整表 SHA-256，以及实际窗口号、设备完整路径与当前波特率。

```json
{
  "source_sha256": "<源文件 SHA-256>",
  "stu_serial_baud_rate": {
    "wnd_device_table_sha256": "<WndDevice 整表 SHA-256>",
    "window_id": 1,
    "device_path": ["通用父设备_串口0"],
    "before": 9600,
    "after": 19200
  }
}
```

```powershell
pwsh -NoProfile -File .\run.ps1 edit --source <原工程.MCS> --spec <串口规格.json> --output <新目录/串口结果.MCS>
```

只接受单个设备窗口中的唯一空串口父设备，端口为 1，8 数据位、1 停止位、无校验，无子设备和通道，无 DDE 连接记录。写入只更新 `WndDevice` 的波特率字段。事务校验出入 BLOB，并核对全部表后再交付。此规格应单独提交。Pro 新增或替换设备、信捷 XD 私有配置和通道导入仍需对应原厂保存件、回环和数据绑定证据。

### 现成策略源码补丁

从最新安全导出生成两个候选BLOB。策略名必须精确命中一个已有策略；默认只接单脚本策略，多动作策略须用`--action-path R,C,A`明确选择已有程序节点。源文件是UTF-8，保留其实际换行。此工具不是MCGS编译器。

```powershell
& 'C:\本机Python\python.exe' -X utf8 .\scripts\native_tool.py strategy-source --export 'D:\验收\基线' --strategy-name '本地开始统计导出' --source 'D:\修改\源码.txt' --out 'D:\验收\候选'
pwsh -NoProfile -File .\run.ps1 apply -Project 'D:\验收\最新快照.MCS' -Manifest 'D:\验收\候选\manifest.json' -Out 'D:\验收\候选工程.MCS'
```

末条命令只有preflight，默认不复制/不改MCS。用户已授权落地时加`-Commit`。就地修改需要用户的任务授权，并提供独立新备份路径：

```powershell
pwsh -NoProfile -File .\run.ps1 apply -Project 'D:\工程\当前.MCS' -Manifest 'D:\验收\候选\manifest.json' -InPlace -Backup 'D:\验收\就地写入前.MCS' -Commit -Report 'D:\验收\事务报告.json'
```

用户此前已指定就地修改且授权仍有效时，直接按此流程备份写入，不为了本技能重复确认。未授权实际写入时只检查清单。

## 固定写入白名单

`apply`当前只支持`update`已有行；每条操作必须精确影响1行，不提供任意SQL、insert/delete或账户写入。

| 表 | 行范围 | 可写字段 |
| --- | --- | --- |
| System | ObjData、ObjPointerRule、StgyAndTrigger、MCGS_RECIPE_*、已有的 MCGS_PICTURE_DATA_数字 | lbContext |
| Stgy | 已证实的iStgyID=0容器 | lbObjects |
| Trigger | 既有iID | lbContext |
| WndUser | 既有iID | lbObjects |
| WndControl | 既有iID | lbObjects |

`Stgy/0/lbObjects`与`System/StgyAndTrigger/lbContext`要求成对列入。调用者负责使用原生解析器证明两份策略语义同步；`native_tool.py strategy-source`已实现此证明。通用写入器校验SHA与字段范围，不声称能验证任意BLOB的业务语义。

Stu 和 Pro 使用同一白名单。图片行用 `resources` 先核原生格式、资源身份和非目标内容。两种工程的基础 JSON `create/edit` 共用运行环境，按家族适配归档并执行全表回读。软件发行号仅记录。

新建窗口要新增WndUser行，`apply`不支持；共享 `run.ps1 new-window` / `tools/新增窗口事务.ps1` 已支持 Stu/Pro，且可用 `-ExportAfter` 复用实际回读。额外窗口字段从显式 `template_key` 原行精确保留，不能任意改写。本项目用受限事务脚本做过：`20261023_IO监视/执行IO监视受限事务.ps1`，只新增清单列出的行（六列`iID/strName/strNote/lbObjects/iDeleteFlag=0/iCompileFlag=0`），其余照本入口的白名单更新与全表比对。
- 该脚本按函数名从`scripts/stu_project.ps1`抽取`FullPath/Sha/SharedHash/ValueFingerprint/SensitiveTable/SafeSystemRow/SafeKey/Connection/ReadDatabase/Capture/StableCopy/CompareMaps/ManifestBlob`。
- 改这些函数的名称或参数会让项目脚本失效；要改时同步修改项目脚本，或先把insert正式并入本入口并补隔离测试。

JSON清单格式：

```json
{
  "input_sha256": "64位当前工程SHA256",
  "operations": [{
    "action": "update", "table": "WndUser", "key_column": "iID", "key": 42,
    "before": {"lbObjects": "binary:旧长度:旧sha256"},
    "values": {"lbObjects": {"blob": "Wnd42.bin", "sha256": "64位新BLOB的SHA256"}}
  }]
}
```

BLOB路径必须相对清单目录且不越界；每个字段有前指纹；重复字段拒绝。基线SHA与字段指纹不匹配时重新取快照并重做补丁，不能删除校验。

实际写入先保全副本/备份，再取得ACE排他连接，复核完整逻辑基线，事务内写入和全表对比，通过后提交，提交后复读。只允许清单所列字段变化，其余表/原行/字段必须精确保留。锁冲突、行数变化、字段越界、内容复读不符时报告失败；失败候选不作为成果。就地失败时保留备份，检查实际状态后再决定恢复，不自动覆盖用户可能已经保存的新内容。

## 原生BLOB封套

- `MCGSZIPE`为8字节标记+两份相同DWORD原文长度+标准zlib数据。随包解码器读取有效标准 zlib 流，不限制压缩等级；保留双长度、容量、Adler、eof 和尾部校验，未知封套拒绝。
- `Stgy`行0保存策略数组；`System/StgyAndTrigger`还保存策略/触发注册。两份必须同步，不可只改其一。
- 改某策略源码时只清该`CStgyFuncProg.compiled`；窗口打开/循环/退出事件分别保留未变缓存。不能把全工程缓存全部清空当修复。
- `iCompileFlag`沿原厂值不等于编译通过证据；缓存非空也不证明最近修改经过了原厂检查。

## 已打开工程的原生持久化

Pro 原生桥编辑使用原厂对象服务和各模块保存链，不通过 ACE 直接写当前 live MCP。磁盘 SHA 的接续只能发生在明确已授权、正常返回且原生完整后像已核对的 own_persistence_boundary；不明外部变化拒绝接纳。commit=false 仅关闭 bridge 主动 Flush/RootSave，原厂 worker 自带保存仍可能落盘。离线工程副本继续遵循上文事务、备份和完整回读规则。

## 结构编辑示例

下面的 PowerShell 示例创建一份新的演示工程，读取首页三个或更多顶层控件的原始身份，删除第二项，再把最后一项移至首位。当前目录应为技能根目录，目标文件名需尚未使用。

```powershell
$sourceFile = Join-Path $PWD '结构演示-原始.MCP'
$outputFile = Join-Path $PWD '结构演示-候选.MCP'
$specFile = Join-Path $PWD '结构演示-编辑.json'
if (Test-Path -LiteralPath $specFile) { throw '请指定新的规格文件名' }
pwsh -NoProfile -File .\run.ps1 create --spec .\assets\pro-3.5-cli\examples\create-button.json --output $sourceFile
if ($LASTEXITCODE) { throw '创建演示工程失败' }
$native = python -B -X utf8 .\assets\pro-3.5-cli\scripts\mcgs_file.py inspect $sourceFile | ConvertFrom-Json
if ($LASTEXITCODE) { throw '读取工程身份失败' }
$page = $native.pages[0]
$controls = @($page.controls)
if ($controls.Count -lt 3) { throw '此示例需要至少三个顶层控件' }
$remove = $controls[1]
$last = $controls.Count - 1
$order = @($last) + @($controls | Where-Object { $_.index -ne 1 -and $_.index -ne $last } | ForEach-Object { $_.index })
$spec = @{
    source_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceFile).Hash.ToLowerInvariant()
    pages = @(@{
        id = $page.id
        remove_controls = @(@{ index = $remove.index; type_id = [Convert]::ToInt32($remove.kind,16); name = $remove.name; sha256 = $remove.sha256 })
        control_order = $order
    })
}
$spec | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $specFile -Encoding utf8
pwsh -NoProfile -File .\run.ps1 edit --source $sourceFile --spec $specFile --output $outputFile
if ($LASTEXITCODE) { throw '候选工程生成失败' }
python -B -X utf8 .\assets\pro-3.5-cli\scripts\mcgs_file.py inspect $outputFile
```

对比前后控件名、顺序和存留控件的 SHA。工具在排他事务中写入候选副本，并重新打开数据库验证全部表；原厂组态检查和编译记录另外采集。页及变量规格见[结构编辑字段](offline-factories.md#既有页控件和变量的结构编辑)。
