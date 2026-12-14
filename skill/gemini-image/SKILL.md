---
name: gemini-image
description: 用 Gemini 网页版生成和修改图片。当用户要求"生成图片/画个图/文生图/出图"或"改一下这张图/去掉某元素/换个风格"时使用。优先调用插件提供的 generate_image / edit_image 工具；通过后台独立 Chrome 驱动 Gemini 网页，不弹窗、不抢焦点、不碰用户日常浏览器。
---

# Gemini 文生图 / 改图

## 优先用工具，不要自己写脚本

装了 `dsh-gemini-image` 插件后，直接调用这两个工具：

| 工具 | 用途 |
|---|---|
| `generate_image` | 新对话生成图片 |
| `edit_image` | 回到原对话修改已有图片（可带 `image` 参数上传本地图） |

它们已经处理了找浏览器、等出图、确认图片身份、把图接进对话这些事。**不要自己拼 CDP 脚本去操作页面**——那样会绕开身份校验，容易抓到旧图。

只有工具报错、需要排查底层问题时，才看后面的「手工排查」。

## 核心原则（最重要）

**改图必须回到原对话里继续，不要开新对话、不要重新上传图。**

原因：Gemini 在同一对话里能看到自己此前生成的图，修改时风格、构图、光照一致性好得多；重新上传会让它"重新理解"图片，容易漂移。

`edit_image` 默认就回到上次出图的对话；要指定对话就传 `conversationId`。

## 生成新图

调用 `generate_image`，`prompt` 写清主体、风格、构图、光线。

输出会返回：`path`（保存路径）、`width`/`height`、`conversationId`。

## 修改已有图

调用 `edit_image`：

- 只给 `prompt` → 改上次那轮对话的最新图
- 给 `conversationId` → 改指定对话
- 给 `image`（本地绝对路径）→ 先把这张图传进对话再改

`prompt` 里要**明确说什么保持不变**，例如"其他元素保持完全不变"。

## 验证出图成功的标志

不用人工数图。工具按身份确认：

- 只认 `model-response` 里的 `blob:` 图（侧边栏缩略图和用户上传图都不算）
- 用 `blob URL + 尺寸` 当身份，必须不在"发问前快照"里
- 核对对话 ID；改图会先确认页面停在目标对话上，否则拒绝
- 网页版拒绝出图（额度、限流、掉登录）时直接报错，不干等超时

所以工具返回成功，就说明图确实是这一轮生成的。

## 交付

拿到图后直接用 `read_image` 查看确认，然后在回复里以 Markdown 图片形式展示，并说明保存路径。不要只给路径不展示。

## 交付前必须自己看一眼图

工具能保证"图是本轮生成的"，但保证不了"图符合你的要求"。所以：

- 取完**立即用 `read_image` 亲眼核对**：内容对不对、构图对不对、要改的地方改了没有
- **只凭"工具返回成功"就交付，等于没验证**

这一步不能省。提示词理解偏差、模型自由发挥，都只有肉眼能发现。

## 首次使用前的准备

首次需要人工登录一次 Google，因为 Google 会拒绝全新的自动化会话。步骤见插件仓库 README 的 “First run: sign in once”。

登录信息存在独立 profile（默认 `~/.dsh/gemini-image/chrome-profile`），与用户日常浏览器完全隔离。

**沙箱注意**：Chrome 必须在沙箱外启动，否则它的 network service 会崩（日志出现 `sandbox initialization failed`）。

## 常见问题

| 现象 | 处理 |
|---|---|
| 提示"似乎无法为您创建任何图片" | 该 profile 未登录 Google，先完成首次登录 |
| 登录时"此浏览器或应用可能不安全" | Google 对自动化环境的风控，用独立真实 Chrome 实例人工登录一次 |
| 工具报额度/限流 | 网页版拒绝了请求。免费账号每日额度会变动，等重置或用别的账号 |
| 改图后图没变 | 确认 `prompt` 明确说了要改什么、什么不变；把图片用 `read_image` 看一眼再判断 |

## 手工排查（仅当工具报错时）

底层驱动脚本在**插件包目录**下（就是安装到 profile 时 link 的那个目录），不在本 skill 目录里。

先用 `glob` / `grep` 工具找到 `dsh-gemini-image-plugin` 目录，确认里面有 `scripts/gemini_image.py`，再相对它执行：

```bash
# 假设已找到插件目录并存入变量，不要裸敲相对路径
python3 "$PLUGIN_DIR/scripts/status.py"    # 健康检查 + 登录态
python3 "$PLUGIN_DIR/scripts/gemini_image.py" conv   # 打印记住的对话 ID
```

如果直接检查页面，记住页面里混着容易认错的图：

- 用户上传的原图（`lh3.googleusercontent.com`，跨域，canvas 污染，`toDataURL` 抛 SecurityError）
- 侧边栏的对话缩略图（同样是大图，但不在 `model-response` 里）
- 其他对话的历史图

```js
// 只认 blob:，且必须在 model-response 里
const im = [...document.querySelectorAll('model-response img')]
  .filter(i => i.naturalWidth > 1000 && (i.src || '').startsWith('blob:'));
```

**不要用 `im[im.length - 1]` 取"最后一张"**，也不要靠"数量变多"判断——SPA 导航会复用 DOM，数量可能不变或包含别的对话的图。
