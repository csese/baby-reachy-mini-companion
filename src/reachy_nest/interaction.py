"""Mode behaviors: soothe, story time, conversation, talkback playback.

Rules enforced here:
- Soothe never depends on the LLM: calming phrases are scripted (real words —
  Kokoro spells out onomatopoeia like "Shhh", so we avoid them).
- Story mode narrates from a fixed, parent-known story list; the LLM is only
  ever given a narrow retelling prompt, no tools.
- Conversation mode uses a child-safe system prompt, no tools, bounded turns.
- The listener is suppressed while talkback audio plays (echo prevention).
"""

from __future__ import annotations
import time
import asyncio
import logging
from typing import Any, Coroutine

import numpy as np

from reachy_nest.media import AudioSink
from reachy_nest.robot import Robot
from reachy_nest.events import EventLog
from reachy_nest.speech import ChildSafeLLM, TextToSpeech


logger = logging.getLogger(__name__)

SOOTHE_PHRASES = [
    "Hush now, little one. You are safe.",
    "There, there. Everything is alright.",
    "Mama and Papa love you very much.",
    "Close your eyes. Time to rest.",
]

STORIES: dict[str, str] = {
    "The Three Little Pigs": (
        "Once upon a time, three little pigs set out to build their own houses. "
        "The first pig built a house of straw. The second pig built a house of sticks. "
        "The third pig worked hard and built a strong house of bricks. "
        "A big wolf came and blew down the straw house, and then the stick house. "
        "But the brick house stood firm, and the three pigs stayed safe and warm inside. "
        "The wolf gave up and went away, and the pigs lived happily ever after. The end."
    ),
    "Goldilocks and the Three Bears": (
        "Once upon a time, a girl named Goldilocks walked into the house of three bears. "
        "She tasted three bowls of porridge: too hot, too cold, and just right. "
        "She tried three chairs: too big, too wide, and just right. "
        "Then she found three beds and fell asleep in the smallest one. "
        "When the bears came home, Goldilocks woke up, said sorry, and ran home to her family. "
        "The bears fixed the little chair and shared a warm dinner together. The end."
    ),
}

CONVERSATION_SYSTEM_PROMPT = (
    "You are Reachy Nest, a gentle home robot speaking with a young child while a parent supervises. "
    "Answer in one or two short, simple, warm sentences. Never discuss scary, violent, or adult topics; "
    "if asked, gently change the subject to something cheerful. Never ask the child for personal "
    "information. You cannot control devices, send messages, or change any settings."
)

STORY_SYSTEM_PROMPT = (
    "You retell classic children's stories in short, calm, cozy language for a toddler at bedtime. "
    "Keep it under 150 words, gentle and soothing, with a happy ending. Do not invent scary elements."
)


class SpeechPlayer:
    """Serializes robot speech and exposes 'is speaking' for echo suppression."""

    def __init__(self, tts: TextToSpeech, sink: AudioSink) -> None:
        """Wrap TTS + audio sink."""
        self._tts = tts
        self._sink = sink
        self._lock = asyncio.Lock()
        self._speaking_until = 0.0

    @property
    def speaking(self) -> bool:
        """True while audio is (estimated to be) coming out of the speaker."""
        return time.monotonic() < self._speaking_until

    async def say(self, text: str, language: str = "en") -> bool:
        """Synthesize and play; returns False if TTS is unavailable."""
        sample_rate, samples = await self._tts.synthesize(text, language=language)
        if samples.size == 0:
            return False
        await self.play_samples(samples, sample_rate)
        return True

    async def play_samples(self, samples: np.ndarray, sample_rate: int) -> float:
        """Play raw audio (used by talkback) with echo suppression bookkeeping."""
        async with self._lock:
            duration = len(samples) / max(sample_rate, 1)
            self._speaking_until = time.monotonic() + duration + 0.5
            await self._sink.play(samples, sample_rate)
            return duration


class InteractionEngine:
    """Owns the per-mode background behavior task."""

    def __init__(
        self,
        robot: Robot,
        player: SpeechPlayer,
        llm: ChildSafeLLM,
        event_log: EventLog,
    ) -> None:
        """Wire dependencies; no behavior runs until a mode starts one."""
        self._robot = robot
        self._player = player
        self._llm = llm
        self._event_log = event_log
        self._task: asyncio.Task[None] | None = None
        self.active_behavior: str | None = None
        self.language = "en"
        self.paused = False

    # --- lifecycle ---

    async def stop(self) -> None:
        """Cancel any running behavior and clear LLM history."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self.active_behavior:
            self._event_log.record("interaction_stop", reason=self.active_behavior)
        self.active_behavior = None
        self.paused = False
        self._llm.reset()

    def _start(self, name: str, coro: Coroutine[Any, Any, None]) -> None:
        self.active_behavior = name
        self.paused = False
        self._task = asyncio.get_running_loop().create_task(coro)
        self._event_log.record("interaction_start", reason=name)

    # --- behaviors ---

    async def start_soothe(self) -> None:
        """Scripted calming loop; no LLM involved."""
        await self.stop()
        self._start("soothe", self._soothe_loop())

    async def start_story(self, title: str | None = None) -> None:
        """Narrate a story from the fixed list."""
        await self.stop()
        self._start("story", self._story_once(title))

    async def start_conversation(self) -> None:
        """Child Q&A loop (requires mic + STT; degrades to a greeting)."""
        await self.stop()
        self._start("conversation", self._conversation_greeting())

    async def _soothe_loop(self) -> None:
        index = 0
        while True:
            if not self.paused:
                phrase = SOOTHE_PHRASES[index % len(SOOTHE_PHRASES)]
                index += 1
                await self._player.say(phrase, language=self.language)
                # Gentle head sway between phrases.
                try:
                    await self._robot.head_move("left")
                    await asyncio.sleep(1.2)
                    await self._robot.head_move("right")
                    await asyncio.sleep(1.2)
                    await self._robot.head_move("center")
                except Exception:
                    logger.debug("Soothe motion unavailable", exc_info=True)
            await asyncio.sleep(8.0)

    async def _story_once(self, title: str | None) -> None:
        chosen = title if title in STORIES else next(iter(STORIES))
        text = STORIES[chosen]
        # Optional local-LLM retelling with a narrow prompt; falls back to the
        # fixed text if the model is unavailable.
        retold = await self._llm.reply(STORY_SYSTEM_PROMPT, f"Retell '{chosen}' for bedtime.")
        narration = retold or text
        await self._player.say(f"Story time. {chosen}.", language=self.language)
        for sentence in narration.split(". "):
            if self.paused:
                break
            clean = sentence.strip().rstrip(".")
            if clean:
                await self._player.say(clean + ".", language=self.language)
        self._event_log.record("story_finished", reason=chosen)
        self.active_behavior = None

    async def _conversation_greeting(self) -> None:
        greeting = await self._llm.reply(CONVERSATION_SYSTEM_PROMPT, "Greet the child in one short cheerful sentence.")
        await self._player.say(greeting or "Hello little friend! I am listening.", language=self.language)
        # The live STT loop runs on hardware (mic + whisper). Kept as a
        # follow-up hook: answer_child() is called by the server when a
        # transcription is available.

    async def answer_child(self, question: str) -> str:
        """Answer one child question (called with an STT transcription)."""
        if self.active_behavior != "conversation" or self.paused:
            return ""
        answer = await self._llm.reply(CONVERSATION_SYSTEM_PROMPT, question)
        if answer:
            await self._player.say(answer, language=self.language)
        return answer
