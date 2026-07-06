# Reachy Nest PRD

Canonical detailed PRD: [docs/PARENT_ROBOT_PRD.md](docs/PARENT_ROBOT_PRD.md)

## Product

Reachy Nest is a parent-controlled, local-first webapp and robot control system for monitoring a child-facing room with Reachy Mini.

The parent should be able to:

- Monitor the robot from a webapp.
- View the robot camera stream on demand.
- Hear the robot microphone stream on demand.
- Receive a parent notification when local cry detection detects a baby crying.
- Use push-to-talk so the robot plays parent audio back in the room.
- Enable controlled child interaction modes for stories and Q&A.
- Turn every behavior on, off, or into a safe passive mode from the app.
- Minimize data leakage by default.

## Core Principles

- Local-first media and AI processing.
- No public robot dashboard.
- No default storage of video, audio, transcripts, or child-related events.
- Deterministic notification delivery for cry and danger alerts.
- Parent-selected modes gate robot behavior.
- Short-lived sessions for parent and media access.
- No secrets, private URLs, phone numbers, raw media, or transcripts in parent-facing logs or verifier reports.

## Modes

| Mode | Purpose |
| --- | --- |
| Idle | Connected but passive; monitoring, media, and child interaction disabled. |
| Monitor | Parent can view/listen on demand; cry and danger detection enabled. |
| Soothe | Constrained soothing behavior when parent allows it. |
| Talkback | Parent-controlled audio playback through the robot. |
| Story | Parent-enabled story mode with narrow child-safe prompting. |
| Conversation | Parent-enabled Q&A mode with child-safe constraints. |

## Acceptance

The product should be considered ready only after the live verifier passes against the physical robot and bridge, including:

- Parent session and route security.
- Privacy settings and event-log checks.
- Mode contracts for Idle, Monitor, Soothe, Talkback, Story, and Conversation.
- Video stream evidence.
- Audio stream evidence.
- Talkback acceptance and physical playback confirmation.
- Test notification delivery.
- Recent real `baby_crying` alert delivery.
- Idle cleanup that disables monitoring, media, and interaction state.

See the full PRD for implementation details, threat model, architecture, phased roadmap, and verification commands.
