# SmartCare 板卡语音 VAD 与静音反馈优化报告

日期：2026-08-16（Asia/Hong_Kong）

## 1. 目标与范围

本次优化只调整讯飞本地唤醒之后的“具体请求录音”阶段，不替换讯飞 MSC 唤醒，不改变百度 ASR/TTS 适配器，也不改变 `SafetyTriage → CareAgent` 的安全先后顺序。

目标包括：

- 使用真正的人声活动检测降低环境杂音触发请求录音的概率；
- 可选声学模块异常时保留无需外部依赖的本地降级；
- 唤醒后用户一直不说话时给出一次自然反馈；
- 静音不进入 ASR、Agent、会话、记忆、Episode 或模型调用；
- 在实时测试页面显示实际 VAD 后端和降级原因。

## 2. 实现结果

请求录音现在读取 16 kHz、单声道、16 位 PCM，每帧20毫秒：

1. `SMARTCARE_AUDIO_VAD_BACKEND=auto` 时优先加载 `webrtcvad-wheels==2.0.14`；
2. 当前固定使用 WebRTC aggressiveness 2，可通过配置在0至3之间调整；
3. WebRTC 模块缺失、动态库加载失败或接口异常时，自动降级到 `AdaptiveEnergyVad`；
4. 自适应降级根据持续观测的环境 RMS 底噪调整阈值，仍受最小和最大阈值约束；
5. 录音保留0.35秒预录缓冲，避免吞掉首字；连续1.2秒非人声后结束话轮；
6. 唤醒后10秒没有有效人声时播放一次“我没有听到您说话。没关系，您再叫一声小康就好。”，随后恢复等待唤醒；
7. 静音提示由本地确定性分支触发，不调用普通模型、独立技能模型或 ASR；播放期间仍暂停讯飞录音，防止自唤醒。

页面状态新增 `vad` 证据，包括请求后端、实际后端、aggressiveness、累计检测帧以及降级原因。面向普通用户的页面只显示“WebRTC人声检测已开启”或“正在使用自适应环境底噪检测”。

## 3. 自动化验证

- 本地语音专项：22/22 通过；
- 本地完整自动化：104/104 通过；
- BM1684 新镜像完整自动化：104/104 通过；
- 新增验证包括：WebRTC 正常选择、模块缺失降级、自适应底噪、VAD 驱动录音与预录缓冲、唤醒后静音只提示一次、静音不调用 ASR、静音不创建 Agent 会话。

自动化使用固定假数据和本地替身，没有发起真实普通模型、独立技能模型、百度 ASR 或百度 TTS 请求。

## 4. BM1684 部署证据

运行镜像：`smartcare-iflytek-voice:ubuntu22.04`

运行容器：`smartcare-dashboard`

部署后的实时状态：

```text
voice.enabled=true
voice.running=true
voice.error=null
wake.backend=iflytek_msc_local
wake.local=true
wake.state=waiting
wake.fallback_reason=""
vad.requested_backend=auto
vad.backend=webrtc
vad.aggressiveness=2
vad.fallback_reason=""
```

容器健康接口返回 `status=ok`，语音循环已经启动并等待“小康”。本次没有清空数据库、会话、记忆或动态技能。

构建时，板卡直连 Docker Hub 出现 IPv6 超时，普通旧版 Docker 构建又遇到已知的软件包签名读取限制。最终使用仓库已有的隔离兼容构建脚本，在临时 `seccomp=unconfined` 构建容器内安装依赖，提交正式运行镜像后删除临时容器；正式 SmartCare 容器仍使用原隔离边界运行。

## 5. 安全边界与未验证项

- VAD 只能决定是否收集一段请求音频，不能执行工具、写数据库或跳过 `SafetyTriage`；
- 急症转写继续跳过普通受理话术，使用固定急救响应；
- 没有真实声学说话样本，因此不能声称远场漏检率、家庭噪声误触发率、首字完整率或真实扬声器可闻性已经验收；
- 尚未实现回声消除、播报中断和免唤醒连续对话窗口；
- WebRTC aggressiveness 2 是通用初始值，应根据现场安静、电视、风扇、近讲和远讲样本再决定是否调整。

建议现场至少统计：唤醒命中率、误唤醒次数/小时、VAD 漏检率、杂音触发率、首字截断率、尾端等待时延和端到端响应时延。
