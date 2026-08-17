# BM1684 讯飞 MSC 本地唤醒适配与验证报告

- 日期：2026-08-16
- 目标目录：`/home/linaro/SmartCareRobot_Suanneng`
- 板卡：BM1684，AArch64，Ubuntu 20.04，glibc 2.31
- 结论：代码适配、SDK 初始化、资源会话、持续麦克风监听和自动化回归通过；真实声学命中与扬声器可闻性等待现场确认
- 脱敏：未输出 `.env` 值、App ID、API Key 或语音凭证

## 1. 改造范围

正式唤醒链由“候选录音先送百度 ASR，再匹配文字前缀”改为：

`arecord 16kHz/单声道/16位PCM → 讯飞MSC本地唤醒 → 命中“小康” → 释放唤醒录音 → 播放唤醒回应 → 请求录音与静音截断 → 百度ASR → 转写过滤 → SafetyTriage → CareAgent → 百度TTS与播放 → 恢复本地唤醒`。

`IflytekMscEngine` 只封装固定 MSC ABI 和本地资源会话；`IflytekWakeDetector` 管理固定 `arecord` 命令、PCM 流、暂停/恢复、进程释放和状态。语言模型不参与唤醒判断。原 `WakeWordMatcher` 保留为配置允许时的降级路径，降级原因进入页面状态。

播放唤醒回应、Agent 回答或后台通知时，`BoardVoiceOutput` 先暂停本地唤醒录音，播放结束后恢复，避免扬声器导致自唤醒。命中后的转写仍先经过杂音过滤和 SafetyTriage，未改变健康及急症边界。

## 2. SDK 二进制兼容定位

旧项目仅发现一份 `libmsc.so`。ELF 审计确认其为 64 位 AArch64，但依赖 `GLIBC_2.33`、`GLIBC_2.34` 与 `GLIBCXX_3.4.29`；BM1684 宿主只提供 glibc 2.31，因此宿主直接加载真实失败：

```text
讯飞MSC动态库加载失败：GLIBC_2.33 not found
```

没有升级或替换板卡系统 glibc。最终使用 Ubuntu 22.04/glibc 2.35 隔离运行镜像，只映射 `/dev/snd`、SmartCare 项目目录和 host network。容器以 `linaro` 的 UID/GID 与声卡附加组运行，不以容器 root 身份写数据库。讯飞 SDK 文件复制到 SmartCare 自己的 `vendor/iflytek_msc/`，运行时不读取 Smartrobotv3 目录。

板卡 Docker 版本较旧，默认构建沙箱会阻断新版软件包签名工具。兼容构建脚本只对不挂载项目、不读取 `.env` 的临时构建容器关闭旧 seccomp 过滤；签名验证保持开启，镜像提交后删除临时容器。正式 SmartCare 容器仍使用默认 seccomp 策略。

## 3. 自动化验证

板卡语音与讯飞专项：

```text
Ran 17 tests in 1.523s
OK
```

新增断言包括：

- 固定 `arecord` PCM 参数输入本地 MSC；
- 唤醒阶段不会调用百度 ASR；
- 本地命中后只对请求录音调用一次 ASR；
- 播放期间暂停唤醒捕获，结束后恢复；
- 页面状态区分讯飞本地后端和 ASR 降级后端。

Ubuntu 22.04 隔离镜像内完整回归：

```text
Ran 99 tests in 8.675s
OK
```

测试没有发起真实普通模型、独立技能模型或百度语音调用。

## 4. 真实板卡探测

无麦克风 SDK 探测依次完成：动态库加载、MSC 登录、唤醒资源加载、唤醒会话创建和正常结束。

```json
{"ok": true, "backend": "iflytek_msc_local", "stage": "library_login_and_session", "credentials_exposed": false}
```

正式服务切换后：

- 容器镜像：`smartcare-iflytek-voice:ubuntu22.04`；
- 服务端口：板卡 `127.0.0.1:8765` 返回 HTTP 200；
- 本地 SSH 转发页面 `127.0.0.1:8876` 返回 HTTP 200；
- 页面后端：`iflytek_msc_local`；
- `local=true`，`fallback_reason` 为空，运行错误为空；
- 容器内持续进程：`arecord -q -D plughw:CARD=Device,DEV=0 -t raw -f S16_LE -c 1 -r 16000`。

服务切换没有执行 `--fresh-start`，没有再次清空数据库。切换时演示用户的会话、记忆、技能、提醒和通知计数仍均为 0。

## 5. 尚未验证

- 现场说“小康”后的真实声学命中；
- 唤醒回应是否从物理扬声器清晰可闻；
- 远场、噪声和方言条件下的召回率；
- 每小时误唤醒次数及不同阈值对比；
- 连续运行稳定性和功耗。

因此本报告只证明本地 SDK 与运行链已经接通，不把它表述为已完成声学效果验收、生产认证或完全离线语音系统。具体请求的 ASR 和回答 TTS 仍依赖在线服务。
