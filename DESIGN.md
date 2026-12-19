---
version: alpha
name: AccuCount
description: 面向中国小微企业的轻量业财一体化 ERP 财务工作台，采用暖灰纸面、白色内容面、墨色文字与深青单一强调色的高密度设计系统。
colors:
  bg: "#f2f1ed"
  surface: "#ffffff"
  surface-soft: "#f8f7f4"
  ink: "#1b1f24"
  ink-soft: "#363c44"
  muted: "#4f5761"
  muted-soft: "#646c76"
  line: "#d9d7d0"
  line-soft: "#e8e6e0"
  brand: "#1c4d5c"
  brand-hover: "#153d49"
  brand-soft: "#e6eff0"
  success: "#1e6b52"
  success-soft: "#eaf4ef"
  warning: "#9a6212"
  warning-soft: "#fbf3e2"
  danger: "#b0392b"
  danger-soft: "#fbece9"
typography:
  heading:
    fontFamily: '"Segoe UI", "PingFang SC", "Microsoft YaHei", "Source Han Sans SC", "Noto Sans CJK SC", sans-serif'
    fontSize: 19px
    fontWeight: 650
    lineHeight: 1.25
  body:
    fontFamily: '"Segoe UI", "PingFang SC", "Microsoft YaHei", "Source Han Sans SC", "Noto Sans CJK SC", sans-serif'
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.5
  small:
    fontFamily: '"Segoe UI", "PingFang SC", "Microsoft YaHei", "Source Han Sans SC", "Noto Sans CJK SC", sans-serif'
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.5
  mono:
    fontFamily: 'SF Mono, JetBrains Mono, Consolas, monospace'
    fontFeature: '"tnum"'
rounded:
  base: 4px
  lg: 6px
spacing:
  sidebar-w: 212px
  header-h: 48px
components:
  button-primary:
    backgroundColor: "{colors.brand}"
    textColor: "{colors.surface}"
    rounded: "{rounded.base}"
    height: 30px
  button-primary-hover:
    backgroundColor: "{colors.brand-hover}"
    textColor: "{colors.surface}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.base}"
    height: 30px
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
  table-header:
    backgroundColor: "#f7f6f2"
    textColor: "{colors.muted}"
---

## Overview

AccuCount 是面向中国小微企业的轻量业财一体化 ERP，覆盖凭证、账簿、报表、进销存、生产制造、税务与 AI 票据入账。

界面采用高信息密度的财务工作台方向：暖灰纸面作为页面底色，白色承载真实数据与表单，墨色文字保证长时间核算阅读，深青作为唯一强调色。视觉层级依靠色块、细边线和字号建立，不依靠装饰性特效。

## Colors

颜色按角色使用，不按页面随意取色：

- **Brand**：深青色是唯一强调色，用于主按钮、当前导航项、链接、选中态、进度强调与键盘焦点环。每屏只保留一个最突出的主操作。
- **Surface 与 Background**：暖灰 `bg` 是应用底色；`surface` 是卡片、表格、弹窗和抽屉中的内容面；`surface-soft` 用于表头、页头、侧栏与弱分组背景。
- **Ink 与 Muted**：`ink` 承载标题和关键金额，`ink-soft` 承载次级正文，`muted` 与 `muted-soft` 承载说明、表头和辅助标签；三者均需满足 WCAG AA 正文对比度，不得再用更浅的灰色做小字。
- **Line**：`line` 用于控件边框、卡片轮廓与表格分隔，`line-soft` 用于内部细分割线。
- **Success / Warning / Danger**：只表达账务状态与风险提示（已审核、留抵或待处理、超期或错误）。语义色必须成对使用对应的 `-soft` 背景与深色文字，不能作为装饰色；数值为零时使用中性墨色，不使用红绿状态色。

## Typography

正文采用系统无衬线字体栈，优先中文界面可读性；页面主标题使用 `heading`，正文与表格使用 `body`，辅助说明使用 `small`。

- 金额、数量、余额、比例等数据列必须启用等宽数字并右对齐；凭证号、科目编码和日期使用 `mono` 或等宽数字，保证纵向对账不跳动。
- 标题使用 `text-wrap: balance`，段落使用 `text-wrap: pretty`，不为标题手工插入多余空格。
- 不随意调整 letter-spacing；仅等宽数字保留轻微字距。

## Layout

主框架由固定宽度的侧栏（`sidebar-w`）与紧凑顶栏（`header-h`）组成。侧栏承载分组导航，顶栏承载账套名称、当前会计期间、角色与账号操作。

- 侧栏按「主工作台 / 业务核算 / 财务报表 / 系统管理」分组；桌面端在常见笔电高度下一屏展示全部入口，不出现侧栏内部滚动。
- 页面内容采用单列自适应流式布局；概览使用「状态条 + 四格 KPI + 主表与指标侧栏」，其余页面优先全宽表格或分栏卡片。
- 卡片间距、表单行距与表格密度保持紧凑；数据优先，减少说明性留白。
- 平板及以下宽度时侧栏收起为抽屉导航，网格改为单列或双列；表格保持列宽，在容器内横向滑动，不压缩数字列。
- 主内容区不得出现页面级横向滚动。

## Elevation & Depth

层级通过色调分层与细边线建立：`bg` → `surface` → `surface-soft`。卡片默认无阴影，仅使用细边线区分边界。

浮层（下拉菜单、弹窗、抽屉、气泡提示）才使用阴影或暗色背景与页面分离；不使用发光、渐变或装饰性投影。固定顶栏与侧栏通过背景色差和边线区分，不通过悬浮位移表现层级。

## Shapes

交互控件与内容卡片使用小圆角，保持财务表格的规整感：常规按钮、输入框、标签与小容器使用 `base`，卡片与弹窗使用 `lg`，状态徽标可使用胶囊形，表单、表格、进度条等不得使用大圆角。

## Components

- **按钮**：主操作用 `button-primary`，悬停使用 `button-primary-hover`；次要操作用白底细边框默认按钮；危险操作只在文字和边框上使用 `danger`。纯图标按钮必须提供 `aria-label`。
- **输入框与表单**：输入控件使用 `input` 的白底、细边框与统一高度；标签放在控件上方并使用 `small` 字号，必填与错误提示靠近字段；聚焦时显示品牌色边框与轻量焦点环。
- **卡片与面板**：内容卡片使用 `card` 表面与细边框；面板标题栏高度紧凑，标题与辅助信息同行排列；操作按钮靠右对齐。
- **表格**：表头使用 `table-header`；行高紧凑，数字列右对齐并显示等宽数字，状态列使用语义标签；固定列只在宽表需要时使用；操作列固定在右侧。
- **KPI 指标**：每格包含标签、粗体等宽数值、单位与一句口径说明；整格可点击进入对应报表，数值使用中性色，仅当存在明确状态含义时使用语义色。
- **状态条与标签**：账务状态条用图标 + 文案说明是否平衡与待处理数量；标签使用语义色浅底深字，并同时提供文字，不单靠颜色区分。
- **空状态**：说明当前列表为空的原因，并给出一个明确的下一步操作（如「录入第一张凭证」「去批量导入发票」「清空筛选」）；只读账号不显示写入按钮。
- **登录页**：桌面端为「账册封面 + 登录表单」双栏，封面承载品牌与借贷平衡示意；窄屏隐藏封面，在表单卡片顶部保留紧凑品牌区。
- **导航**：侧栏当前项使用深色底与白色文字，分组标题使用 `small` 字号与 `muted` 色；顶栏显示当前会计期间。

## Do's and Don'ts

- Do 使用 Ant Design 组件配合语义 CSS 变量与全局覆盖层，不引入 Tailwind 或第二套组件体系。
- Do 为每个页面保留唯一 `h1` 主标题，为所有交互控件提供键盘可达的 `focus-visible` 焦点环。
- Do 遵守 `prefers-reduced-motion`：只允许必要的交互过渡，属性限于 `transform` 与 `opacity`，时长不超过 200ms，且不主动添加装饰动画。
- Do 用细边线、留白与字号建立层级，金额和日期保持等宽数字。
- Don't 使用渐变、发光、彩色渐变卡片、悬浮位移动画或装饰性阴影。
- Don't 在同一屏引入第二个强调色；语义色仅用于状态与风险。
- Don't 使用低于 AA 对比度的浅灰文字，也不在正文中混用旧版浅灰内联色值。
- Don't 在移动端把宽表压扁；保持列宽并允许容器内横向滑动。
- Don't 为图标按钮省略可访问名称，也不用纯颜色表达状态。