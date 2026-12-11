import asyncio
import random
import time

from config import Config
from core.emotions import parse_emotion
from core.memory import DialogueMemory
from core.personality import _decrutch, _is_russian
from core import prompts
from logger import logger


class Brain:
    def __init__(self):
        self.memory = DialogueMemory()
        self._last_request = 0.0

    async def generate(self, system: str, user: str) -> tuple[str, str]:
        now = time.monotonic()
        since_last = now - self._last_request
        if since_last < 2.0:
            await asyncio.sleep(2.0 - since_last)
        # Троттл обновляем сразу: иначе серия ошибок даёт burst повторных
        # запросов, когда провайдер LLM и так под нагрузкой.
        self._last_request = time.monotonic()

        messages = [{"role": "system", "content": system}]
        messages.extend(self.memory.get_context(12))
        messages.append({"role": "user", "content": user})

        from core.llm import LLMError, chat as llm_chat

        try:
            # 180, а не 300: sanitize всё равно режет до ~220 символов,
            # хвост генерации под нагрузкой — лишние секунды молчания.
            text = await asyncio.to_thread(
                llm_chat, messages, Config.LLM_MODEL, 180, 0.85
            )
        except LLMError as e:
            logger.warning(f"LLM chat: {e}")
            return random.choice(prompts._CHAT_FALLBACKS), "neutral"
        if not text:
            return random.choice(prompts._CHAT_FALLBACKS), "neutral"

        self.memory.add_user(user)
        clean, emotion = parse_emotion(text)
        # Тот же вычищатель костылей, что у vision-фраз: «жалкое подобие» в
        # чате звучит так же фальшиво, как и в комментарии по кадру.
        clean = _decrutch(clean)
        if not _is_russian(clean):
            logger.warning(f"LLM chat: ответ не по-русски, заготовка: {clean[:80]}")
            return random.choice(prompts._CHAT_FALLBACKS), "neutral"
        self.memory.add_assistant(clean)
        logger.info(f"LLM chat: {Config.llm_label()}")
        return clean, emotion
