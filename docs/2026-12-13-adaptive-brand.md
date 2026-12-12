# EvolvMem 星云标志与主题

同一个界面中可以同时出现深色和浅色区域。选择图标时，以承载图标的区域为准。工作区设置、登录态和权限不参与图标加载。

```mermaid
flowchart TD
    Start[打开页面或切换主题] --> Host{图标显示在哪里}
    Host -->|网页| Sky{星图或深色标题栏}
    Sky -->|是| Night[浅金星云]
    Sky -->|否| Day[墨蓝金色星云]
    Host -->|Windows 连接中心| Night
    Host -->|标签页和插件| Media[浏览器或宿主配色]
    Host -->|任务栏与系统托盘| Shell[Windows 系统配色]
    Media -->|浅| Day
    Media -->|深| Night
    Shell -->|浅| Day
    Shell -->|深| Night
    Night --> Tray{托盘图标}
    Day --> Tray
    Tray -->|是| Status[叠加原有连接状态圆点]
    Tray -->|否| Show[保持透明背景]
```

- V2 的星图顶部保持黑色。浅银、雾灰工作区选择墨蓝版，石墨黑选择浅金版。V1 深蓝导航选择浅金版。登录和错误页面内嵌图片，无需向受保护的资源地址发请求。
- 浏览器标签按浏览器报告的深浅配色选择 PNG，编辑器插件使用带配色查询的自包含 SVG。没有主题能力的 ICO 文件使用对比度较高的墨蓝金色版。
- Windows 连接中心和标题栏为深色。大图标和通知区读取 SystemUsesLightTheme，在主题通知和定时刷新时重新选择。只迁移当前安装的两个标准快捷方式中原本指向旧版图标的链接。
- 两份透明矢量母版保存在 `evolvmem/web_static/v2/assets/evolvmem-galaxy{,-light}.svg`。使用 Node 和 sharp 0.34.5 运行 `node scripts/build_brand_assets.cjs`，可生成 WebP、PNG、ICO 和自包含图标，并刷新登录页的嵌入图片。Windows 资源文件使用 rsrc v0.10.2 生成。

```sh
cd client/go
for app in agent bootstrap tray
do
  rsrc -arch amd64 -ico internal/brand/assets/evolvmem.ico -o "cmd/evolvmem-$app/rsrc_windows_amd64.syso"
done
```

通过隔离浏览器用例 `tests/browser/adaptive_logo.e2e.cjs` 检查跨页切换、主题保存、手机宽度与旧版入口。Windows 使用 `go test ./cmd/evolvmem-tray` 验证图标句柄、透明边缘和状态点。
