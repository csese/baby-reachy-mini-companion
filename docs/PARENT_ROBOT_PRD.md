# Reachy Nest Parent Control And Monitoring PRD

## 1. Product Positioning

Reachy Nest is a parent-controlled home robot companion for monitoring a child-facing room, checking video/audio, receiving deterministic alerts, and optionally letting the robot speak or interact in controlled modes.

Camera frames, microphone audio, transcripts, and model inputs should stay on the home network by default. Remote access should expose only what the parent explicitly requests: status, commands, live media sessions, and minimal alerts.

This is a supervision aid, not a certified baby monitor, medical device, or replacement for an adult caregiver.

## 3. Product Goals

1. Let a parent open a phone webapp and see whether the robot is online, asleep, monitoring, soothing, or interacting.
2. Let a parent view the robot camera stream on demand.
3. Let a parent hear the robot microphone stream on demand.
4. Detect baby crying locally and notify the parent through a selected messaging channel.
5. Let the parent push-to-talk from the phone and have the robot play that audio or speak it using a configured parent voice.
6. Let the parent enable an interaction mode where the robot can answer questions or tell stories to the child.
7. Let the parent turn every behavior on/off from the app.
8. Minimize data leakage by default.

## 4. Non-Goals

- No public robot dashboard.
- No continuous cloud video or audio relay.
- No default storage of video, audio, transcripts, or child-related events.
- No medical diagnosis, sleep safety claims, or emergency service automation.
- No unbounded autonomous behavior around a child.
- No LLM-dependent delivery for critical parent notifications.

## 5. Users

Primary user: the parent, using an installed phone PWA.

Secondary user: the child, who may hear the robot soothe, answer, or tell stories when a parent-selected mode allows it.

Operator user: the developer/parent maintaining the local robot, bridge, Tailscale access, and notifier configuration.

## 6. Modes

The app should expose these modes as the product contract:


| Mode         | Camera           | Mic Monitor      | Cry Detection | Robot Speaks                   | LLM Interaction    | Notes                                                |
| ------------ | ---------------- | ---------------- | ------------- | ------------------------------ | ------------------ | ---------------------------------------------------- |
| Off          | Off              | Off              | Off           | No                             | No                 | Robot app stopped or motors disabled.                |
| Idle         | Off by default   | Off              | Off           | No                             | No                 | Connected but passive.                               |
| Monitor      | Parent on-demand | Parent on-demand | On            | No unless alert/soothe enabled | No                 | Default home-monitoring mode.                        |
| Soothe       | Parent on-demand | Optional         | On            | Yes, constrained               | No or limited      | Calm scripted/local responses only.                  |
| Talkback     | Optional         | Optional         | Optional      | Parent-controlled              | No                 | Walkie-talkie mode.                                  |
| Story        | Optional         | Off by default   | Optional      | Yes                            | Yes, narrow prompt | Storytelling only.                                   |
| Conversation | Optional         | Off by default   | Optional      | Yes                            | Yes                | Q&A with child-safe prompt and parent-visible state. |


Mode changes must be visible in the app and auditable in a privacy-preserving event log.

## 7. Functional Requirements

### Parent Webapp

- Show robot online/offline state.
- Show current mode and feature toggles.
- Wake, sleep, pause, hold still, and power off the robot.
- Switch modes: Idle, Monitor, Soothe, Talkback, Story, Conversation.
- Start/stop live video explicitly.
- Start/stop live audio explicitly.
- Push-to-talk from phone to robot.
- Show latest alert timestamp, type, and delivery status.
- Show whether notifications are configured.
- Require explicit confirmation for destructive actions such as power off.

### Monitoring

- Camera stream must be off until the parent starts it.
- Audio monitor must be off until the parent starts it.
- Cry detection can run continuously in Monitor/Soothe mode
- Alerts should include minimal text by default.
- Snapshots should be opt-in per alert type.

### Notifications

- Start with Signal as the supported backend because code already exists.
- Add a notification provider interface before adding Telegram or WhatsApp.
- Alert payloads should support text-only and optional snapshot.
- Parent should be able to send a test alert from the app.
- Delivery failures should be visible in app status.

### Talkback

- Parent can hold a button, speak into the phone, release, and have the robot play the audio.
- First version can send recorded audio clips, not full duplex real-time audio.
- Later version can use WebRTC for lower latency.
- Push-to-talk must have a clear active indicator on the phone and robot.
- Robot should suppress its own listener while talkback audio is playing.

### Parent Voice

- MVP should play the parent's recorded audio directly.
- "Speak with my own voice" should be a later feature using a local voice clone or local TTS voice profile.
- Parent voice generation must be opt-in, stored locally, and unavailable to autonomous LLM mode unless explicitly enabled.

### Child Interaction

- Story mode: robot tells short, calm stories with constrained prompts and no open-ended web access.
- Conversation mode: robot can answer child questions and ask simple follow-ups.
- Parent can pause or exit immediately.
- LLM should not be allowed to send notifications, change security settings, or enable media streams.
- Safety-critical detection remains deterministic code.

## 8. Architecture

IDEA of architecture:

```text
Phone PWA
  |
  | HTTPS over Tailscale, authenticated
  v
Thin Control Bridge
  |
  | command/status only, allow-listed routes
  v
Robot App on home machine / robot
  |
  | local camera, mic, models, robot SDK
  v
Reachy Mini
```

Media should use a different path from commands:

- LAN or Tailscale direct WebRTC for video/audio where possible.
- MJPEG video is acceptable for MVP and debugging.
- Avoid routing continuous video/audio through public cloud infrastructure.
- Avoid storing media by default.

## 9. Data Leakage Requirements

- No camera/audio cloud processing by default.
- No default transcript storage.
- No default image/audio retention.
- No secrets in frontend build artifacts.
- No tokens in URLs.
- No logs containing phone numbers, raw transcripts, image paths, or alert attachments unless debug mode is explicitly enabled.
- Rotate any token that appears in command output, chat, docs, screenshots, or logs.
- Use separate tokens for parent control, robot agent, and notification gateway.
- Prefer Tailscale identity plus short-lived session auth over long-lived browser localStorage tokens.
- Disable FastAPI docs on exposed services.
- Keep CORS explicit.
