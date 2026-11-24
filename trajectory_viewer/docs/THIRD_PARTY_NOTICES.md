# 第三方前端组件

查看器把以下固定版本保存在 `web/assets/vendor/`，运行时不会从 CDN 下载：

| 组件 | 版本 | 用途 | 许可证 |
|---|---:|---|---|
| Marked | 18.0.10 | 将 Assistant 回复及文件 Markdown 解析为 HTML | MIT |
| DOMPurify | 3.4.14 | 清理解析后的 HTML，阻止脚本注入 | Apache-2.0 / MPL-2.0 |

许可证原文分别保存在：

- `web/assets/vendor/LICENSE.marked`
- `web/assets/vendor/LICENSE.DOMPurify`

分发文件 SHA-256：

```text
4cf47dfebb7f614a08fc0a579ab0fe407ff0ed2b717bf953040c85b2f493a4f0  marked.esm.js
c9b47d08c160843d5e51fdd3f67a6a2c15e2ee26d3b84ec5132288e947a55fcf  purify.es.js
```
