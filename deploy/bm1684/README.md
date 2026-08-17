# BM1684 讯飞本地唤醒部署

BM1684 当前系统为 Ubuntu 20.04/glibc 2.31，而已有讯飞 AArch64 MSC SDK 依赖 glibc 2.34 及更新的 C++ 运行库。不要替换板卡系统 glibc。SmartCare 使用隔离容器运行语音服务，同时只映射以下必要资源：

- `/dev/snd`：USB 麦克风与扬声器；
- SmartCare 项目目录：源码、`.env`、数据库和讯飞授权资源；
- host network：保持测试台仍仅监听板卡 `127.0.0.1:8765`。

镜像固定安装轻量级 `webrtcvad-wheels==2.0.14`。请求录音优先使用 WebRTC VAD；若模块异常，运行时会明确显示原因并降级到自适应能量检测，不影响讯飞唤醒链继续工作。

构建镜像：

```bash
docker build -f deploy/bm1684/Dockerfile.iflytek-voice -t smartcare-iflytek-voice:ubuntu22.04 .
```

若板卡无法直连 Docker Hub，可只在构建时指定可信镜像代理，不需要修改 Docker 守护进程：

```bash
docker build --build-arg BASE_IMAGE=dockerproxy.net/library/ubuntu:22.04 \
  -f deploy/bm1684/Dockerfile.iflytek-voice -t smartcare-iflytek-voice:ubuntu22.04 .
```

BM1684 当前旧版 Docker 构建器不能为构建阶段单独放行新版软件包签名工具所需的系统调用，可使用兼容脚本。脚本的临时容器不挂载项目、不读取 `.env`，提交镜像后立即删除；正式运行容器仍使用默认隔离策略：

```bash
bash scripts/build_iflytek_runtime_image_legacy.sh
```

先验证讯飞库、授权和资源会话：

```bash
docker run --rm --env-file .env -e PYTHONPATH=/workspace/src \
  -v "$PWD:/workspace" -w /workspace smartcare-iflytek-voice:ubuntu22.04 \
  python3 scripts/probe_iflytek_wake.py
```

启动服务：

```bash
bash scripts/run_iflytek_dashboard_container.sh
```

测试容器脚本默认在每次启动前清空动态技能、技能构建记录、技能状态、提醒记录、待执行调度和相关通知，保留普通会话、健康档案与长期记忆，使技能进化演示始终从零技能开始。该行为由显式 Dashboard 确认参数完成；未来需要跨重启保留技能时，先设置 `SMARTCARE_CLEAR_SKILLS_ON_START=false`。

容器以当前 `linaro` 用户和声卡设备组运行，不以容器 root 身份写数据库。讯飞资源缺失或初始化失败时，SmartCare 会保留真实原因，并根据 `.env` 中的降级开关决定是否使用 ASR 文字门控。
