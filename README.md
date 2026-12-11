# aTrust 自动登录助手

采用 **Windows 事件钩子（SetWinEventHook）** 监听窗口激活/显示事件：只有当你把 aTrust 窗口切到前台、或它的登录页弹出/标题变化时才会被唤醒去自动登录，其余时间线程完全挂起等待事件，**空闲 CPU 占用 ≈ 0%**，不做任何轮询。

## 使用步骤

**方式 A：安装版（推荐）** —— 双击 `aTrustAutoLogin_Setup.exe` 按向导安装（详见下方「安装版」一节），全程图形界面：填账号密码 → 点「启动监听」→ 完成。监听是无窗口后台进程，双击主程序会弹一个确认提示框，关掉即可。

**方式 B：便携版** —— 解压 `atrust-autologin-portable-20260907.zip` 到任意目录直接用（详见下方「便携版」一节），不需要安装任何东西。

**方式 C：源码运行**（开发者）—— 本目录是源码：`python config_gui.py` 打开图形界面（需要带 tkinter 和 CustomTkinter 的 Python，如 `C:\Python314\python.exe`）；或 `python atrust_autologin.py` 直接启动监听（主监听器只使用 Windows 标准库 ctypes，不需要 pyautogui、pyperclip 或 pywin32）。config.json 填法：

```json
{
  "username": "你的账号",
  "password": "",
  "enabled": true
}
```

请在 GUI 或 CLI 中设置密码；示例中的空字段只是兼容旧配置格式。

图形界面顶部显示监听状态，底部固定提供保存与启停按钮，小窗口可滚动中间内容。
修改账号、密码或运行设置后会提示未保存，支持 `Ctrl+S` 保存，关闭时可选择保存、放弃或取消。
「开机启动监听」开关会立即更新启动项。坐标设置默认折叠，点击「展开设置」后可编辑。
日志区仅缓存最近 1000 行，阅读历史时不会自动跳到末尾。「清空显示」仅清理界面内容，完整日志仍保留在 `atrust.log`。

- GUI 和 CLI 会使用当前 Windows 用户的 DPAPI 保存密码，写入 `password_dpapi`，并清空明文和旧的 base64 字段。DPAPI 密文只能由保存时的 Windows 用户解密；迁移到另一台电脑或另一个用户前需要重新设置密码。
- 旧版本的 `password`/`password_b64` 仍可读取；下次通过 GUI/CLI 保存时会自动迁移。`--encode` 仅保留作旧配置迁移工具，不应被当作加密方式。
- 修改配置**无需重启脚本**，每次检测都会热加载。
- 已做单实例保护：重复启动不会跑两份（第二份会提示并自动退出）。

## 工作原理

- 注册系统级 WinEvent 钩子，监听四类事件：窗口激活（切到前台）、窗口显示、窗口标题变化、对话框弹出。
- 事件到达时才工作：判断窗口标题是否含 `aTrust` → 取登录按钮位置像素判断是否在登录页 → 自动登录。
- 判定是登录页后：激活窗口 → 每一步重新核验前台窗口、进程映像、窗口几何和控件命中 → 直接通过 Unicode `SendInput` 输入账号密码 → 点击「登录」。密码不再经过剪贴板。
- 登录后进入 `cooldown_after_login` 秒冷却期，防止重复点击。
- 脚本启动时也会扫一次当前窗口，避免「脚本晚于 aTrust 启动」时漏掉。
- **两道防误触**：窗口必须同时满足「标题含关键词」+「客户区 ≥ `min_client_size`」；aTrust 的托盘小窗/提示条标题也叫 aTrust（实测仅 237×39），尺寸门槛可把它过滤掉。最小化窗口（取不到像素）同样跳过。
- **自动校正（`auto_correct`，默认开）**：触发时在窗口截图里实时搜索蓝色登录按钮（连通域定位，按钮中央的白色"登录"文字不会干扰），找到后按按钮实际位置 + 轴向比例偏移推算输入框位置。窗口移动、等比/非等比缩放都能适应（离线仿真 5 种尺寸，最大误差 0.9px）；找不到按钮时退回固定坐标缩放。

## 文件说明（源码目录）

| 文件 | 作用 |
|---|---|
| `atrust_autologin.py` | 主脚本，事件驱动监听 + 自动登录（打包后为 `atrust_autologin.exe`） |
| `config_gui.py` | 图形配置界面（打包后为 `config_gui.exe`） |
| `config_cli.py` | 命令行配置器（打包后为 `config_cli.exe`） |
| `setup_installer.py` / `uninstaller.py` | 安装向导 / 卸载器（打包后为 `aTrustAutoLogin_Setup.exe` / `uninstall.exe`） |
| `config.json` | 配置文件（账号、DPAPI 密文、坐标、开关）；密码字段由 GUI/CLI 写入 |
| `config_store.py` | 配置校验、原子写入、旧密码迁移和 Windows DPAPI 封装 |
| `process_control.py` / `listener_identity.py` | 按完整映像路径和创建时间核验进程，避免误停其他副本 |
| `build/` | 打包工作区（PyInstaller 资产、测试脚本、`dist/` 最终产物） |
| `atrust-autologin-portable-20260907.zip` | 便携版发布包 |

**用户实际拿到的只有 exe**：安装版 = 1 个 `aTrustAutoLogin_Setup.exe`；便携版 = 3 个 exe + `config.json` + `使用说明.txt` + `停止后台监听.bat`，仅此而已——上面这些 `.py` 是源码，不随产物分发。

## 辅助命令

```
python atrust_autologin.py --test      # 检测当前 aTrust 窗口：是否登录页、按钮像素颜色
python atrust_autologin.py --probe     # 实时显示鼠标坐标+像素色，用来定坐标
python atrust_autologin.py --selftest  # 资源安全自检：验证限流生效、量出各项开销
python atrust_autologin.py --encode         # 旧配置迁移辅助；密码在隐藏提示中输入，base64 不是加密
```

建议每次改动配置后跑一次 `--selftest`，确认各项开销正常、限流生效。

## 资源保护（重要，请勿随意放宽）

aTrust 启动瞬间会**一次性抛出成批窗口事件**。早期版本对事件不做任何限流，每个事件都要跑一次
「0.8 秒延时 + 全屏截图 + 连通域图像识别」，几十个事件就能让主线程阻塞近一分钟，并持续高频占用
GDI/GPU 资源 —— 在双显卡笔记本上这**可能诱发显卡驱动超时（TDR，蓝屏 0x116）**。

现在的实现做了四层保护：

| 机制 | 配置项 | 默认 | 作用 |
|---|---|---|---|
| 事件去重 | — | 内建 | 同一批事件里同一个窗口只处理一次，杜绝风暴被放大 |
| 检测限流 | `min_detect_interval` | 2 秒 | 两次检测的最小间隔，期间事件排队重试而非丢弃 |
| 每分钟熔断 | `max_detects_per_minute` | 20 次 | 超出上限直接暂停检测 |
| 截图限流 | `max_screenshots_per_sec` | 2 次 | GDI 截图开销大，限制每秒次数 |

另外两处关键设计：

- **廉价判断优先**（`cheap_check_first`）：每个事件先用一次 `GetPixel` 单点取色（约 6ms）判断是否像登录页，
  只有命中才做昂贵的截图+图像识别。真正的精确定位放在 `do_login` 里 —— 每次登录只跑一次。
- **默认不监听 `EVENT_OBJECT_SHOW`**（`watch_object_show`）：它在任何控件显示时都会触发，
  一个窗口初始化就是几十上百个事件，是事件风暴的主要来源；登录窗弹出已被
  「窗口激活 / 标题变化 / 对话框弹出」完整覆盖。

被限流的事件不会丢失，会放回队列每约 0.5 秒重试一次，因此**不会漏登录**。

开机自启的延迟（config.json 的 `startup_delay`，建议 60~90 秒）同样是保护措施：
刚进桌面时显卡驱动尚未稳定，此时抢焦点/截图风险最高，开机自启场景建议开启。
v1.2.0 起配置界面新增「**开机满 N 秒后开始监听**」输入框（0~600 秒），与该配置项实时同步；
延迟只在开机自启时生效——手动/界面启动监听仍然立即开始，不受影响。

## 常见调整（都在 config.json）

| 问题 | 调整方法 |
|---|---|
| 点不到输入框/按钮 | `--probe` 取坐标后改 `coords`（基于 1382×854 窗口，脚本会按窗口大小自动缩放） |
| 分辨率/主题变了 | 改 `coords.design_size` 为当前登录窗客户区尺寸（开着 `auto_correct` 时通常不用改） |
| 误把托盘小窗当登录页 | 调大 `min_client_size`（默认 550×300） |
| 每次协议框都不勾选 | 把 `click_checkbox` 改为 `true` |
| 登录按钮颜色不同 | `--test` 看实际像素，改 `login_button_color` 的 RGB |
| 填得太快窗口没画完 | 加大 `trigger_delay`（默认 0.8 秒） |
| 担心事件漏掉 | 把 `fallback_scan_interval` 设成 60（每 60 秒兜底扫一次，默认 0 = 不轮询） |
| 想临时停用 | `enabled` 改为 `false` |
| 嫌日志太吵 | `verbose` 改为 `false`，只在真正登录时打印 |

## 本机实测记录

| 验证项 | 结果 |
|---|---|
| 空闲是否轮询 | 否，纯事件等待，0% CPU |
| 事件捕获 | 打开记事本立即捕获「窗口显示 / 窗口激活」，并正确判定为非登录页、不误点 |
| 登录页识别 | 按钮像素 `(28,110,255)`，判定为登录页 ✅ |
| 点击精度 | 账号框/密码框点击后聚焦蓝框蓝色像素 0 → 1102，均精准命中 |
| 单实例 | 第二个实例提示「另一个实例已在运行中」并退出 ✅ |
| 图形界面 | 构建/保存/坐标校验/启停监听 全部通过；监听日志可实时回显到界面 ✅ |
| 图形界面 v1.2.0 | 全新 CustomTkinter 界面 + 新图标，截屏冒烟通过；关窗即退（TerminateProcess，修复输入法 DLL 退出阻塞）✅ |
| 事件风暴防护 | 连续 12 个事件 → 只执行 1 次检测，队列稳定不增长；限流后每 0.5 秒重试，不漏登录 ✅ |
| 最坏单次开销 | 图像识别 210ms → 59ms（受连通域面积上限保护），单点取色约 6ms ✅ |
| 截图限流 | 连续请求 10 次仅放行 2 次（每秒上限 2 次） ✅ |

### 资源占用实测（稳定运行后）

| 指标 | 实测值 |
|---|---|
| 空闲 CPU | **0.00%**（30 秒采样，CPU 时间增量为 0 —— 纯事件等待，不轮询） |
| 常驻内存 | 主进程 37 MB，监听子进程 4.6 MB |
| GDI / USER 对象 | 2 / 4（系统上限各 10000，**无 DC 泄漏**） |
| 极端风暴（100 事件/秒 × 15 秒 = 1446 个） | 只放行 8 次检测，CPU 实测 0.00% |
| 常规检测单次耗时 | 6.1 ms（未命中登录页） |
| 每分钟 CPU 上限（20 次 × 6.1ms） | **0.20%** |
| 理论最坏（20 次全走图像识别） | 2.04% |

**关于 6ms 的取色开销**：实测确认瓶颈是 `GetPixel` 本身而非 `GetDC`（缓存 DC 后仍是 6.08ms）——这是从 GPU 显存回读像素的系统级开销，代码优化不掉，只能靠限流控制。这也解释了蓝屏的成因：无限流时，每秒 100 次事件就等于每秒 100 次 GPU 回读 + GDI 截图。

坐标通过对登录页截图做**连通域分析**实测得出（非肉眼估算）：账号 `(1059,295)`、密码 `(1059,385)`、勾选框 `(815,466)`、登录按钮 `(1059,533)`，基准 `1382×854`。

**关于移动窗口**：不影响。坐标是相对窗口客户区实时换算的（`ClientToScreen` 取当前原点 + 按窗口实际大小缩放），窗口挪到哪里都点得准。已实测：把窗口移动 +250,+180 后按钮像素依然精确命中 `(28,110,255)`。唯一需要注意的是**改变窗口大小**（布局按比例缩放，一般也兼容；极端情况用「坐标探针」重新校准）。

## 安装版（setup 安装程序，推荐）

`aTrustAutoLogin_Setup.exe`（约 55 MB 单文件）是**标准安装程序**：双击按向导操作，全程图形化。

- **向导页**：选择安装目录（默认 `%LOCALAPPDATA%\Programs\aTrustAutoLogin`，写入 HKCU，无需管理员）→ 勾选桌面/开始菜单快捷方式、开机自启 → 进度条 → 完成；
- **开机自启**：写 HKCU Run 键，启动的是无窗口监听程序，开机不会有任何黑窗；也可随时在配置界面勾选「开机自动启动监听」开关；
- **卸载**：系统「设置 → 应用和功能」里会出现「aTrust 自动登录助手」，一键卸载；安装目录内也自带 `uninstall.exe`。卸载会停止后台监听、删除快捷方式与注册表项；`config.json`（含账号密码）默认一并删除，可在卸载界面勾选保留；
- **升级安装**：重新运行 setup 会保留已有 `config.json`（账号密码不丢）；
- **静默安装/卸载**（供脚本使用）：`aTrustAutoLogin_Setup.exe /S`、`uninstall.exe /S`；
- **图形界面全覆盖**：配置界面里可完成 账号密码/参数、启动/停止监听、检测登录页、环境自检（--doctor）、坐标校准（--calibrate）、坐标探针、开机自启开关、开机延迟监听、打开日志、打开程序目录——无需再碰命令行。

> 首次运行提示：setup 与内部程序均未做代码签名，SmartScreen/杀软可能拦截，选择「仍要运行」/添加信任即可。

**公司电脑报毒处理**（v1.1.1 起所有 exe 已带版本信息与图标，误报率会降低但未签名程序仍可能被拦）：
- 拦截表现：SmartScreen「已保护你的电脑」（点「更多信息 → 仍要运行」）、或杀软（Defender/360/火绒/企业 EDR）提示木马/风险程序；
- 处理：把**整个安装目录**（默认 `%LOCALAPPDATA%\Programs\aTrustAutoLogin`）加入杀软白名单/信任区；企业 EDR 无自助权限时需联系 IT 加白，说明这是自己安装的自动化登录工具；
- 判别是否误报：本工具是纯 Python 标准库实现（无网络外联代码，仅模拟本机键鼠输入写 aTrust 客户端），报毒为「未签名 + 打包器」特征所致；不放心的可以在虚拟机里先跑 `config_cli.exe` 菜单 3 的环境自检核对行为。

**「点启动监听说已在运行、点停止监听又说没在运行」**（v1.1.1 已修复）：旧版单实例互斥是全机唯一，但 pid 文件只写在各自目录——电脑上同时存在安装版和便携版（或旧副本）时，A 目录的界面看不到 B 目录的 pid 文件，就会出现该矛盾。新版：启动/停止前都会**全机按进程名查找**监听实例（消息会标明「来自某目录」），停止监听可结束任意目录的实例；启动后 4 秒验证进程真正存活，失败会复位按钮并提示原因。

**关闭配置界面不影响监听**（v1.1.2 行为修正）：旧版点 X 关窗会连后台监听一起停掉；v1.1.2 起**关闭窗口只退出界面本身**，监听以无窗口方式继续驻留后台（这正是它的设计本意）。下次打开配置界面会自动识别并显示「后台监听运行中（pid xxx）」。要停止监听请点界面上的「停止监听」按钮（关窗前后都有效）。开机自启走的也是这条无窗口路径：登录 Windows 后监听自动驻留，全程无窗。

## v1.2.0 更新内容

- **界面焕新**：配置界面用 CustomTkinter 全面重写 —— 现代卡片式布局、圆角控件、浅色主题、新配色（主色 `#2563EB`），窗口过小时自动出滚动条，低分辨率/高 DPI 屏幕也能正常使用；
- **全新图标**：蓝色渐变圆角底 + 白色盾牌对勾（Tabler Icons，MIT 授权），所有 exe 与窗口标题栏统一更换；
- **「开机满 N 秒后开始监听」配置项**：开机自启时，等开机满 N 秒（0~600，按系统真实运行时长 `GetTickCount64` 锚定）才开始监听，规避刚进桌面时显卡驱动未稳定的高危窗口期；该项**仅对开机自启生效**，手动/界面启动监听始终立即开始；
- **修复关窗挂死**：v1.2.0 一度存在点 X 后进程不退出的缺陷（第三方输入法 DLL 在进程退出分离阶段阻塞，py-spy 栈实证），现改为硬终止自身，关窗即干净退出，监听驻留行为与 v1.1.2 一致；
- **升级提示**：v1.2.0 的 Setup / 便携包界面与内部程序均有变化，老用户请重新运行 `aTrustAutoLogin_Setup.exe`（配置保留）或重新解压便携包覆盖。

## 便携版（迁移到其它电脑）

`atrust-autologin-portable-20260907.zip`（约 32.2 MB）是**独立可执行版本**：三个 exe 由 PyInstaller 打包，内置完整 Python 运行时，目标电脑**不需要安装 Python、pip 或任何依赖**（要求 Windows 10/11 64 位）。

| 文件 | 作用 |
|---|---|
| `atrust_autologin.exe` | 监听主程序（**无窗口后台运行**，双击会弹确认提示框，输出写入 `atrust.log`） |
| `config_gui.exe` | 图形配置界面（含 tkinter，填账号密码/启停/开机自启开关/校准） |
| `config_cli.exe` | 命令行配置器（GUI 打不开时的后备） |
| `停止后台监听.bat` | 一键停止后台监听（按进程名结束并清理 pid 文件） |
| `使用说明.txt` | 新机快速上手 |

**迁移步骤**：解压到新电脑任意目录 → 双击 `config_gui.exe`（或 `config_cli.exe`）填账号密码 → 双击 `atrust_autologin.exe`，会弹一个「已在后台运行」提示框，点确定关掉即可，监听在后台静默守着，日志见同目录 `atrust.log`；停止：双击 `停止后台监听.bat`，或 GUI/CLI 菜单里选「停止监听」，或命令行 `atrust_autologin.exe --stop`。重复双击不会启动第二个实例（单实例互斥）。发布包的 `config.json` **已脱敏**（不含账号密码），密码不出本机。开机自启：在 `config_gui.exe` 里勾选「开机自动启动监听」（登录 Windows 后无窗口自动运行；旧版的 `安装开机自启.bat` 已移除，用过的请重新勾选一次）。

**换机兼容性要点**（已内置处理）：
- 三个脚本均已支持 frozen 模式：`config.json`/日志放在 **exe 同目录**（不再相对 `__file__`）；
- GUI 在打包版下直接启动同目录的 `atrust_autologin.exe`，不再寻找 Python 解释器；
- 主程序是 **noconsole（GUI 子系统）**：双击运行时 `sys.stdout` 为 None，启动时统一重定向到 `atrust.log`（UTF-8，超 1MB 自动轮转）；GUI/CLI 启动它时给**空标准句柄**（等价资源管理器双击），保证任何启动方式下日志都完整落盘；
- 新机建议先在 CLI 菜单选 3 跑环境自检（`--doctor`）：检查 DPI 缩放、管理员权限（aTrust 以管理员运行时本工具也必须管理员，否则 UIPI 拦截模拟输入）、截图/取色/剪贴板（失败自动回退逐字符输入）；
- 登录按钮位置是**运行时图像识别**，分辨率/缩放不同也能自动对准。

**打包方法**（本机重建测试安装包时）：在已安装 `requirements.txt` 依赖的 Windows Python 环境执行：

```
python build/build_release.py
```

该脚本依次生成四个程序，并将它们嵌入 `release-dist/aTrustAutoLogin_Setup-test.exe`；中间文件位于 `release-build/`。也可按以下命令分别构建组件：
```
pyinstaller --onefile --noconsole --name atrust_autologin atrust_autologin.py   # venv 3.13（无窗口后台监听）
pyinstaller --onefile --console   --name config_cli        config_cli.py        # venv 3.13
pyinstaller --onefile --windowed  --name config_gui        config_gui.py        # venv314-gui（需要 tkinter）
pyinstaller --onefile --windowed  --name uninstall         uninstaller.py       # venv314-gui
pyinstaller --onefile --windowed  --name aTrustAutoLogin_Setup setup_installer.py --add-binary "dist/atrust_autologin.exe;payload" --add-binary "dist/config_gui.exe;payload" --add-binary "dist/config_cli.exe;payload" --add-binary "dist/uninstall.exe;payload"   # venv314-gui（--add-binary 必须用绝对路径）
```
注意：`requirements.txt` 中 CustomTkinter/Pillow/svglib/reportlab/PyInstaller 是配置界面或构建依赖；主监听器仍只使用标准库。`build/repack_portable.py` 从 `config.example.json` 生成空凭据配置，绝不把便携目录中现有的 `config.json` 打进发布包，并在成功校验后才替换旧 ZIP。

## 卸载 / 还原环境

- **安装版**：系统「设置 → 应用和功能」里找「aTrust 自动登录助手」一键卸载；或双击安装目录内的 `uninstall.exe`。卸载会自动停止监听、删除快捷方式与注册表项；
- **便携版**：先双击 `停止后台监听.bat`，然后整个文件夹删除即可（`config.json` 含 DPAPI 密文和账号，注意别误发他人）。

卸载器只删除本软件明确拥有的文件；勾选保留配置时会留下 `config.json` 及其他用户文件。源码模式运行 `python uninstaller.py /S` 会直接拒绝执行，避免把 Python 安装目录当作卸载目标。

## 测试与验证

仓库提供不需要登录窗口、安装器或真实账号的标准库回归测试：

```
python -m unittest discover -s tests -v
python -m compileall -q atrust_autologin.py config_store.py process_control.py config_cli.py config_gui.py setup_installer.py uninstaller.py build tests
```

测试覆盖 DPAPI/旧配置迁移（使用 mock）、配置损坏时保留原文件、发布包凭据脱敏、发布 ZIP 原子替换、卸载保留用户文件、源码模式卸载保护，以及按完整进程映像核验后停止进程。未在真实 aTrust 登录窗口上执行自动输入，也未执行真实安装/卸载。

GUI 回归测试覆盖密码显示切换、已有监听的按钮状态、过期启动回调、进程退出后的状态恢复、未保存修改与关闭取消，以及日志突增时分批处理和历史阅读位置。

## 排障记录

- **旧版本依赖提示**：主监听程序已移除 pyautogui、pyperclip、pywin32 依赖；源码 GUI 只需要当前 Python 和 CustomTkinter。升级后请重新运行配置界面，不要按旧提示额外安装这些包。
- **bat 报 `'cho' 不是内部或外部命令` / 中文乱码**：bat 文件曾是 UTF-8 编码，在 GBK 控制台下解析错乱。已全部转为中文 Windows 标准的 GBK/ANSI 编码，并去掉 `chcp 65001`。
- **图形界面日志全是乱码**：监听子进程经管道输出时，中文 Windows 的 Python 默认用 GBK 编码，而界面按 UTF-8 解码。已让界面启动子进程时强制 `PYTHONIOENCODING=utf-8`。
- **后台监听「半哑巴」**：主程序改为 noconsole 后，被 CLI/GUI 以带句柄方式（`shell=True` / 管道）启动时 `sys.stdout` 不是 None，输出写进无人读取的管道而非日志，GUI 一关监听器就完全失声。已统一改为**空标准句柄启动**（等价资源管理器双击）：子进程 stdout 恒为 None → 输出恒写 `atrust.log`，GUI 改为定时尾随日志增量显示，CLI 读取日志增量展示。
- **测试坑**：noconsole exe 只有在「无控制台且无标准句柄」时 stdout 才是 None；从 bash/管道启动会拿到管道句柄。工作台沙箱还会在调用结束时回收分离的子进程——端到端测试必须在单次调用内完成启动、验证、停止。
- **启动 aTrust 时蓝屏（STOP 0x116 VIDEO_TDR_FAILURE）**：见下方专门章节。

## 安全提示

- 新配置的密码使用 Windows 当前用户 DPAPI 保护；`config.json` 仍应视为敏感文件，不要上传、复制给其他用户或放在共享目录。
- 旧配置中的明文/base64 密码只为兼容读取；保存后会迁移为 DPAPI。DPAPI 解密失败时程序会暂停自动登录，GUI/CLI 要求重新输入，避免把坏密文静默降级为其他字段。
- 自动输入前默认要求窗口所属映像名为 `aTrust.exe` 或 `aTrustAgent.exe`。若实际客户端使用不同文件名，请在配置中填写可信客户端的绝对路径 `trusted_executable_path`，不要仅依靠窗口标题。
- 该工具只是代填你本人的凭据，遇到短信二次认证等额外验证仍需手动处理。

## 关于蓝屏 0x116（重要）

本机曾出现过：设置开机自启后，启动 aTrust 时系统蓝屏。
事件查看器记录为 `0x00000116 (VIDEO_TDR_FAILURE)`，参数 3 为 `0xc000009a`（资源不足）。

**这不等于一定是本工具造成的**，但它确实暴露了本工具的一个真实缺陷，已修复：

- **缺陷**：早期版本对窗口事件不做任何去重/限流，aTrust 启动瞬间的成批事件会让每个事件都跑一次
  「0.8 秒阻塞 + 截图 + 最长 210ms 的图像识别」，累计可达几十秒的 CPU 满载与高频 GDI 截图。
  在 4GB 显存的双显卡笔记本（本机为 AMD 610M + RTX 5070 Laptop）上，这种资源压力**可能成为 TDR 的诱因**。
- **修复**：事件去重 + 检测限流 + 每分钟熔断 + 截图限流 + 廉价判断优先 + 默认不监听高频的
  `EVENT_OBJECT_SHOW` + 开机延迟启动。修复后单次最坏开销从 210ms 降到 59ms，
  实测 12 个连续事件只触发 1 次检测，且事件会排队重试、不会漏登录。

**其他同样值得怀疑的因素**（本工具无法控制，建议一并排查）：

1. aTrust 自带**内核级网络过滤驱动** `aTrustNetflt_1`（`SdpNetFilter1.sys`），内核驱动异常同样可直接蓝屏。
2. 混合显卡切换：AMD 集显 + NVIDIA 独显协作时 TDR 较为常见，建议确认两块显卡驱动都是厂商最新版。
3. 若 `C:\Windows\MEMORY.DMP` 存在，可用 WinDbg 执行 `!analyze -v` 查看是哪个驱动触发的 TDR。

**恢复使用的建议步骤**（先验证稳定，再恢复自启）：

1. 先手动启动监听（双击 `atrust_autologin.exe`，或界面里的「启动监听」），观察 2~3 天是否正常。
2. 跑 `atrust_autologin.exe --selftest`（或 CLI 菜单）确认限流生效。
3. 确认稳定后再在配置界面勾选「开机自动启动监听」恢复自启。
4. 若之后仍出现 0x116，请**先取消自启**，并考虑更新显卡驱动或排查 aTrust 自身驱动。
