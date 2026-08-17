# 讯飞 MSC 本地唤醒运行资源

SmartCare 的正式板卡唤醒后端从本目录读取讯飞 MSC 动态库和唤醒资源：

```text
vendor/iflytek_msc/
├─ libmsc.so
├─ msc.cfg
└─ res/ivw/wakeupresource.jet
```

这些文件来自单独授权的讯飞 Linux AArch64 SDK，不随 Python 包发布，也不应提交到公共仓库。部署者需要确认 SDK 授权允许在目标板卡上使用，并在本地 `.env` 中配置 `SMARTCARE_IFLYTEK_APP_ID`。

运行时只把 16 kHz、单声道、16 位 PCM 音频送入板卡本地 MSC 唤醒引擎。命中唤醒词后才启动 SmartCare 的请求录音和百度 ASR。若资源或授权初始化失败，是否允许回退到 ASR 文字门控由 `SMARTCARE_VOICE_WAKE_FALLBACK_TO_TRANSCRIPT` 控制，真实失败原因会显示在测试台状态中。
