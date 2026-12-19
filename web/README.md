# 先问再做 · 静态网页

这是给 Qoder Site / HackFlows Gallery 用的零构建前端：只有 `index.html`、`styles.css`、`app.js`、`demo-data.js`。不需要 Node，也不需要打包。

## 本地预览

在仓库根目录执行：

```bash
python3 -m http.server 8080 --directory web
```

浏览器打开 [http://127.0.0.1:8080](http://127.0.0.1:8080)。

页面顶部可以切换 **大理站决赛版** 和 **HackFlows 通用版**。默认是 Demo replay：内置样例会标明「demo replay」，不是真实访谈。

## 部署到 Qoder Site

1. 把本目录 `web/` 作为站点根目录上传或关联。
2. 确认站点能直接打开 `index.html`，并且 `styles.css`、`app.js`、`demo-data.js` 与它在同一层。
3. 不要上传 `.env`、API Key、或 `sessions/` 里的真实访谈存档。

如果平台要求填写入口文件，填 `index.html`。

## 现场调用模型（可选）

工作台可以选择「现场调用 OpenAI 兼容接口」，在浏览器里填写 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`。密钥只存在当前浏览器的 `sessionStorage`。

注意：

- 目标接口必须允许浏览器跨域（CORS）。DeepSeek 官方接口通常不允许网页直接调用，这时请改用命令行 `python3 app.py`。
- 网页演示不能替代命令行里的确定性护栏存档。正式调研请跑 CLI，再用 `python3 aggregate.py sessions/` 生成看板。

## 和命令行的关系

| 能力 | 网页 | 命令行 |
| --- | --- | --- |
| 双模式切换 | 有 | `--mode dali` / `--mode general` |
| 自定义画像 | HackFlows 通用版可填 | `--mode general --persona "..."` |
| 提问 / 原话护栏 | 回放展示拦截样例；现场模式会做同样的本地检查 | `hooks/check_question.py`、`hooks/check_quotes.py` |
| 红队复核 | 展示样例面板 | `--redteam` 或 `python3 redteam.py <存档>` |
| 多场看板 | 用内置样例汇总 | `python3 aggregate.py sessions/` |
