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

CSV 包含窗口、设备完整路径、通道名称、变量绑定、读写类型、寄存器、地址、数据类型和通道处理字段。Pro 信捷 XD 已核实 M 继电器、Y27 继电器，以及 D 寄存器第 00 位、16 位有符号二进制、32 位浮点数和 32 位有符号二进制。通道处理在对应原厂样本中为空。空表导出列标题，未知通道保留在 JSON 诊断中。驱动路径按工程中的实测字段返回，无法取得时为 `null`。输出文件须放在新的输出目录内，目录的上一级须存在。CSV 使用统一的引号转义。Pro 已验证的在线设备操作按[原生工程入口](pro-native-engineering.md)的实际驱动范围执行。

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

只接受单个设备窗口中的唯一空串口父设备，端口为 1，8 数据位、1 停止位、无校验，无子设备和通道，无 DDE 连接记录。写入只更新 `WndDevice` 的波特率字段。事务校验出入 BLOB，并核对全部表后再交付。此规格应单独提交。

### Pro 通用串口父设备

以下操作支持 Pro `3.5.2.12210` 唯一已编译且未删除的设备窗口，要求原工程无 DDE 连接记录。先在拟修改的源工程运行 `device-inspect`，再把源文件 SHA-256、`wnd_device_table_sha256` 和窗口号填入单独的 `edit` 规格。输出目录须为新目录。

```json
{
  "source_sha256": "<源文件 SHA-256>",
  "pro_serial_parent": {
    "operation": "add-default",
    "wnd_device_table_sha256": "<WndDevice 整表 SHA-256>",
    "window_id": 1,
    "device_path": ["通用串口父设备0"]
  }
}
```

```powershell
pwsh -NoProfile -File .\run.ps1 edit --source <原工程.MCP> --spec <串口规格.json> --output <新目录/串口结果.MCP>
```

`add-default` 从空设备窗口新增默认名称的通用串口父设备，配置为端口 1、9600 波特、8 数据位、1 停止位、无校验，子设备和通道为空。`set-baud` 要求同样配置的唯一空串口父设备，`device_path` 填写实际路径，并额外填写 `"before": 9600, "after": 19200`，两个值可反向填写。新增和双向切换已通过新副本的全表回读。验收时重新执行 `device-inspect`，核对设备路径和波特率。

### Pro 信捷 XD 默认子设备

`add-xd-default` 从与源工程的串口父设备配置匹配的原厂保存件新增一个默认信捷 XD 子设备。支持 Pro `3.5.2.12210` 的空通道布局。先在原厂软件内对副本添加默认 XD 子设备，保存为独立的供体工程。分别对源工程和供体执行 `device-inspect`，填写各自的文件和设备窗口整表指纹。规格中的 `device_path` 指向源工程的串口父设备。

```json
{
  "source_sha256": "<源文件 SHA-256>",
  "pro_serial_parent": {
    "operation": "add-xd-default",
    "wnd_device_table_sha256": "<源 WndDevice 整表 SHA-256>",
    "window_id": 1,
    "device_path": ["通用串口父设备0"],
    "donor": {
      "source": "D:/工程/原厂默认XD.mcp",
      "source_sha256": "<供体文件 SHA-256>",
      "wnd_device_table_sha256": "<供体 WndDevice 整表 SHA-256>"
    }
  }
}
```

使用与串口父设备相同的独立 `edit` 命令，并通过 `device-inspect` 核对新副本的父子层级、驱动和通道数。默认 XD 新增已通过全表文件回读。

### 导入 Pro 信捷 XD 原厂通道 CSV

`import-xd-channels` 用符合原厂格式的 CSV 更新现有信捷 XD 子设备的通道。将 `device_path` 填为 `device-inspect` 返回的两级完整路径，`csv` 提供原厂 CSV 路径及文件 SHA-256。继续使用独立的 `edit` 命令和新的输出目录。

```json
{
  "source_sha256": "<源文件 SHA-256>",
  "pro_serial_parent": {
    "operation": "import-xd-channels",
    "wnd_device_table_sha256": "<源 WndDevice 整表 SHA-256>",
    "window_id": 1,
    "device_path": ["通用串口父设备0", "设备0"],
    "csv": {
      "source": "D:/工程/原厂XD通道.csv",
      "sha256": "<CSV 文件 SHA-256>"
    }
  }
}
```

接受信捷 XD 驱动 `7.009` 的原厂 CSV 格式。可使用原厂导出的文件，也可按相同格式离线生成。设备名、驱动身份、路径和列须与目标设备匹配，保留原厂列顺序和 GBK 编码。诊断入口生成的通用 CSV 用于回读。M 和 D 地址按本机驱动帮助使用十进制。32 位数据占两个连续 D 字，起始地址须为第二个字保留空间。

| 寄存器地址或起始地址 | 数据类型 | 读写类型 |
| --- | --- | --- |
| M0 至 M20479 | 继电器位 | 只读、读写 |
| D0 至 D20479 | 第 00 位、16 位有符号二进制 | 读写 |
| D0 至 D20478 | 32 位浮点数、32 位有符号二进制 | 读写 |
| Y27 | 继电器位，八进制地址 | 读写 |

Y 的其他地址、D 只读、未绑定 D、其他数据类型和读写方式仍按未验证配置处理。

通道名不得重复，寄存器、类型和地址的组合也不得重复。采集频次须为 1，偏移和通道处理须为空。已绑定的变量须在目标工程中按名称唯一命中且类型一致，会写入目标工程的实际变量 ID。完成后对新工程执行 `device-inspect`，核对通道地址、数据类型及变量绑定。三个原厂 CSV 导入的副本分别回读到 9、10 和 14 个通道，12 张表均通过事务核对，设备整表指纹与对应原厂保存件一致。含六个变量绑定的 14 通道副本通过原厂组态检查，结果为 0 错 0 警。原厂保存、关闭重开后独立回读，12 张表的逻辑值、设备整表指纹和设备归档均与离线副本一致。

从空设备窗口开始时，依次运行 `add-default`、`set-baud`、`add-xd-default`、`import-xd-channels`。每一步输出新的工程副本，下步对该副本重新调用 `device-inspect` 取得源与整表指纹。同一调用只提交一个 `pro_serial_parent` 操作。需要生成 CSV 用于人工核对时使用 `device-inspect --channels-csv`，导入使用原厂设备窗口导出的 CSV 或同格式的离线文件。

四步离线链路的设备整表指纹和设备归档与已通过原厂验收的 14 通道导入副本一致。12 张表中有 11 张逻辑值一致，差异为链路保留了初始工程的 `System.MCGSLINGUIST`。原厂关闭重开已核实的是 14 通道导入副本。整台设备的离线替换无对应写入入口。PLC 实机通信和模拟运行待验证。

### Pro 联合离线验收工程

设备事务完成后，以最后一个工程副本为源，使用普通 `edit` 在同一份规格的 `add_variables` 和 `add_pages` 中新增变量与包含五种原生动作的页面。顶层 `source_sha256` 使用这份源工程指纹，`template_page_id` 使用其中的实际模板页 ID。事务交付一个独立 MCP。对该 MCP 执行 `inspect` 核对按钮及其变量 ID，并用 `device-inspect` 核对 19200 波特的串口父设备、XD 子设备和通道绑定。联合样本通过 12 张表回读，设备整表指纹及归档与源副本一致。联合工程另在 Pro 3.5.2.12210 中执行一次原厂全工程检查，结果为 0 错 0 警。原厂进程退出后独立回读，12 张表逻辑值、设备整表和归档、五种按钮动作及变量绑定均与离线原件一致。联合工程的显式关闭重开待验证。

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
| WndDevice | 既有非负整数iWndDevID | lbObjects |

`Stgy/0/lbObjects`与`System/StgyAndTrigger/lbContext`要求成对列入。调用者负责使用原生解析器证明两份策略语义同步；`native_tool.py strategy-source`已实现此证明。`WndDevice` 行更新目前仅由 `native_tool.py sync-tags-offline` / `run.ps1 sync-plc-offline` 对已识别的 `Inovance_EVOs_Ethernet_FreeTag` 设备窗口执行无损编解码与同步（详见[汇川 PLC 与 FreeTag 同步](plc-freetag-sync.md)），其他未知设备保持原样。通用写入器校验SHA与字段范围，不声称能验证任意BLOB的业务语义。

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
