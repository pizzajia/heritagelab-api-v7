# 非遗文创工坊

![非遗文创工坊封面](docs/cover.png)

[参赛网站](https://app-gso836vbggsh.miaoda.online) · [技术总结](docs/technical-report.md) · [答辩演示文稿](docs/defense.pptx) · [演讲与答问](docs/talk.md)

《非遗文创工坊》面向对传统工艺感兴趣的学习者和创作者。用户可以查阅苏绣、竹编等 13 个非遗主题的资料，围绕具体技法提问，再用 AI 设计文创图案，或把自己的照片转成剪纸草稿。在个人空间保存作品后，用户可以选择是否分享到社区。

参赛作品名沿用封面。正式站页面仍显示“非遗文化工坊”。前端与后端独立发布，推送本仓库不会更新秒哒静态站。

## 源码导航

| 路径 | 用途 |
| --- | --- |
| miaoda/ | 参赛版首页、12 个子页面和 37 个脚本，含正式站尚未同步的提示文字修订 |
| frontend/ | 原同源前端、受限管理界面及共用样式与资源 |
| backend/api/、backend/services/ | FastAPI 路由、权限、问答、生图、剪纸与作品服务 |
| backend/db/、data/ | 数据库结构、公开种子资料与图录封面 |
| prototype/papercut/ | 剪纸图形处理及渲染 |
| adapter/gateway.py、serve.py | 跨域网关、内网应用启动与部署配置 |
| test_competition.py | 临时数据库测试，使用模拟密钥 |
| docs/ | 作品封面、首页截图、生成示例、技术报告及答辩材料 |

## 本地复现

在仓库根目录使用 Python 3.12 和独立虚拟环境。下面为 Windows PowerShell 命令。运行测试和构建无需真实模型密钥。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe -B test_competition.py
.\.venv\Scripts\python.exe -B build_public.py
```

构建输出在 `dist/public/`。再次构建前需移走原输出，以免混入旧文件。该目录不含管理员界面。静态站默认连接原 Railway 公开接口，其他来源需由服务配置跨域白名单。不要把生产密钥写进前端。

本地完整调试可在独立工作目录设置环境变量 `HL_STATE` 指向空目录，先执行 `python init_public_data.py --db <HL_STATE>/data/app.db`，再执行 `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000`。该方式使用同源 frontend 页面。不要在本地测试目录放置生产 .env。参赛版联调配置及验收范围见技术总结。

## 使用限制

免费 AI 服务由站方提供，问答和绘图每人每日各 5 次，全站按固定预留值累计限制 4.20 元。预算、分类上限或异常保护均可能影响可用性。真实费用以服务商记录为准。云服务是否持续可用还取决于托管额度。提交代码之前，请排除环境文件、登录凭据、运行数据库与用户上传。


## 账号与个人密钥

Railway 镜像同时提供公开前端。秒哒独立站点仍需单独发布 dist/public 的内容。
通过头像菜单进入账号与 API Key，分别设置 DeepSeek 和火山方舟，启用后对应调用不占免费额度。连接测试只访问模型列表。剪纸视觉功能还需设置 ARK_PAPERCUT_VISION_MODEL。

阿里云短信需要配置 SMS_ACCESS_KEY_ID、SMS_ACCESS_KEY_SECRET、SMS_SIGN_NAME、SMS_TEMPLATE_CODE，模板参数为 code。使用仅具备发送短信权限的凭据。没有配置时保留密码登录。老用户先用原账号登录，再绑定手机号。

首次启动自动在 HL_STATE 下创建 .account.key，线上为 /state/heritage/.account.key。请单独安全备份，勿写入仓库或公开目录。也可在首次启动前配置稳定的 Fernet 格式 HL_ACCOUNT_KEY。已有数据时切勿替换或删除原密钥。手机号以带密钥摘要和掩码存储，API Key 加密保存。
