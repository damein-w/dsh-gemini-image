---
name: gemini-image
description: 用 Gemini 网页版生成和修改图片。当用户要求"生成图片/画个图/文生图/出图"或"改一下这张图/去掉某元素/换个风格"时使用。通过后台独立 Chrome 驱动 Gemini 网页，不弹窗、不抢焦点、不碰用户日常浏览器。
---

# Gemini 文生图 / 改图

## 核心原则（最重要）

**改图必须回到原对话里继续，不要开新对话、不要重新上传图。**

原因：Gemini 在同一对话里能看到自己此前生成的图，修改时风格、构图、光照一致性好得多；重新上传会让它"重新理解"图片，容易漂移。

出图后脚本会自动记住对话 ID，`--follow` 会自动回到该对话。

## 环境自检

每次使用前先确认后台浏览器活着：

```bash
python3 scripts/status.py
```

输出 `{"reachable": true, "signedIn": true}` 即可直接用。`reachable: false` 表示后台浏览器没起来（第一次生成时会自动拉起）；`signedIn: false` 表示该 profile 还没登录 Google。

## 启动浏览器

后台独立 Chrome，窗口移出屏幕，与用户日常 Chrome 完全隔离，所以**不需要**关掉用户正在用的浏览器：

```bash
python3 scripts/gemini_image.py new "任意提示词" out.png
```

`new` 发现 9333 端口不通时会自动拉起：

```
<chrome> --user-data-dir=~/.dsh/gemini-image/chrome-profile \
         --remote-debugging-port=9333 --no-first-run --no-default-browser-check \
         --window-size=1280,900 --window-position=-2400,-2400 https://gemini.google.com/app
```

**沙箱注意**：如果宿主进程在沙箱里跑，Chrome 的 network service 会崩（日志出现 `sandbox initialization failed`），这时需要以更宽的权限运行。

**登录态**：这个 profile 需要首次人工登录一次 Google，之后长期有效。首次登录步骤见仓库 README 的 “First run: sign in once”。

## 生成新图

```bash
python3 scripts/gemini_image.py new "提示词，写清主体/风格/构图/光线" my-picture.png
```

输出 JSON：`{"ok": true, "path": "...", "bytes": N, "width": W, "height": H, "conversationId": "..."}`。

## 修改已有图

```bash
# 在当前记住的对话里继续改（改图默认走这条）
python3 scripts/gemini_image.py follow "把画面里所有人物去掉，其他元素保持完全不变" v2.png

# 指定某个对话
python3 scripts/gemini_image.py follow "换成夜景" v3.png --conv <conversationId>
```

## 用户自己给图要改

先上传，再在原对话里改：

```bash
python3 scripts/gemini_image.py follow "把这张图改成水彩风格，保留构图" out.png --upload /绝对路径/input.jpg
```

`--upload` 用 `DOM.setFileInputFiles` 塞进 Gemini 动态创建的 `input[type=file]`，不会弹系统文件框。

## 坑与注意

| 问题 | 处理 |
|---|---|
| 未登录时提示"似乎无法为您创建任何图片" | 必须登录。未登录 Gemini 直接拒绝出图 |
| 登录时"此浏览器或应用可能不安全" | Google 对自动化环境的风控。用独立真实 Chrome 实例（脚本默认就是这么做的），人工登录一次 |
| 点「上传文件」会弹系统文件框 | 用 `MutationObserver` 捕获动态创建的 `input[type=file]`，再用 `DOM.setFileInputFiles` 设值，不要真点 |
| 沙箱内启动 Chrome 崩溃 | Chrome 需要能在沙箱外启动 |
| 图片是 blob: URL 抓不到 | 用 canvas 重绘成 dataURL 再导出（脚本已实现） |
| 对话 URL 里的 `utm_source` 参数 | 重新导航到 `https://gemini.google.com/app/<id>` 即可回到干净对话 |

## 验证出图成功的标志

插件的 `generate_image` / `edit_image` 已经内置了判定，不需要人工数图。它按身份确认：

- 只认 `model-response` 里的 `blob:` 图（侧边栏缩略图和用户上传图都不算）
- 用 `blob URL + 尺寸` 当身份，必须不在"发问前快照"里
- 核对对话 ID；`follow` 会先确认页面停在目标对话上，否则拒绝改
- 网页版拒绝出图（额度、限流、掉登录）时直接报错，不干等超时

所以工具返回 `ok: true` 就说明图确实是这一轮生成的。

## 交付

拿到图后直接用 `read_image` 查看确认，然后在回复里以 Markdown 图片形式展示，并说明保存路径。不要只给路径不展示。

## 交付前必须自己看一眼图

工具能保证"图是本轮生成的"，但保证不了"图符合你的要求"。所以：

- 取完**立即用 `read_image` 亲眼核对**：内容对不对、构图对不对、要改的地方改了没有
- **只凭"工具返回成功"就交付，等于没验证**

这一步不能省。提示词理解偏差、模型自由发挥，都只有肉眼能发现。

## 手动排查（仅当工具报错时）

如果怀疑抓取逻辑本身有问题，可以自己看页面：

```js
// 只认 blob:，且必须是 model-response 里的
const im = [...document.querySelectorAll('model-response img')]
  .filter(i => i.naturalWidth > 1000 && (i.src || '').startsWith('blob:'));
```

页面里同时混着容易认错的图：

- 用户上传的原图（`lh3.googleusercontent.com`，跨域，canvas 会污染，`toDataURL` 抛 SecurityError）
- 侧边栏的对话缩略图（同样是大图，但不在 `model-response` 里）
- 其他对话的历史图

**不要用 `im[im.length - 1]` 取"最后一张"**，也不要靠"数量变多"判断——SPA 导航会复用 DOM，数量可能不变或包含别的对话的图。
