import asyncio
import logging
import os
from typing import Any

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

LOG = logging.getLogger(__name__)
AIRTABLE_API = "https://api.airtable.com/v0"
LETTERS = ("A", "B", "C", "D")
FIELD_NAMES = {
    "question": "Вопрос",
    "A": "Вариант A",
    "B": "Вариант B",
    "C": "Вариант C",
    "D": "Вариант D",
    "correct": "Правильный вариант",
    "explanation": "Пояснение",
}


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def _field_text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name", "")
    return str(value or "").strip()


def load_questions() -> list[dict[str, str]]:
    token = required_env("AIRTABLE_TOKEN")
    base_id = required_env("AIRTABLE_BASE_ID")
    table_id = required_env("AIRTABLE_TABLE_ID")
    url = f"{AIRTABLE_API}/{base_id}/{table_id}"
    headers = {"Authorization": f"Bearer {token}"}
    params: dict[str, Any] = {"pageSize": 100}
    questions: list[dict[str, str]] = []

    while True:
        response = requests.get(url, headers=headers, params=params, timeout=20)
        response.raise_for_status()
        payload = response.json()

        for record in payload.get("records", []):
            fields = record.get("fields", {})
            question = {
                "question": _field_text(fields.get(FIELD_NAMES["question"])),
                **{
                    letter: _field_text(fields.get(FIELD_NAMES[letter]))
                    for letter in LETTERS
                },
                "correct": _field_text(fields.get(FIELD_NAMES["correct"])).upper(),
                "explanation": _field_text(fields.get(FIELD_NAMES["explanation"])),
            }
            if (
                question["question"]
                and all(question[letter] for letter in LETTERS)
                and question["correct"] in LETTERS
            ):
                questions.append(question)
            else:
                LOG.warning("Skipping an incomplete or invalid Airtable question.")

        offset = payload.get("offset")
        if not offset:
            break
        params["offset"] = offset

    if not questions:
        raise RuntimeError(
            "Airtable has no complete questions. Check the field names and records."
        )
    return questions


def question_keyboard(question: dict[str, str], index: int) -> InlineKeyboardMarkup:
    buttons = []
    for letter in LETTERS:
        label = f"{letter}. {question[letter]}"
        if len(label) > 64:
            label = label[:61] + "…"
        buttons.append(
            [
                InlineKeyboardButton(
                    label,
                    callback_data=f"quiz:answer:{index}:{letter}",
                )
            ]
        )
    return InlineKeyboardMarkup(buttons)


def question_text(question: dict[str, str], index: int, total: int) -> str:
    return f"Вопрос {index + 1} из {total}\n\n{question['question']}"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Привет! Нажми кнопку, чтобы начать тест.",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("Начать тест", callback_data="quiz:start")]]
        ),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Нажми «Начать тест», чтобы пройти вопросы из общей таблицы."
    )


async def begin_quiz(
    query: Any, context: ContextTypes.DEFAULT_TYPE
) -> None:
    await query.answer()
    try:
        questions = await asyncio.to_thread(load_questions)
    except (requests.RequestException, RuntimeError) as exc:
        LOG.exception("Could not load questions from Airtable.")
        await query.edit_message_text(
            "Не получилось загрузить вопросы. Проверьте подключение к Airtable "
            "и попробуйте позже."
        )
        return

    context.user_data["quiz"] = {
        "questions": questions,
        "index": 0,
        "score": 0,
        "finished": False,
    }
    first = questions[0]
    await query.edit_message_text(
        question_text(first, 0, len(questions)),
        reply_markup=question_keyboard(first, 0),
    )


async def handle_answer(
    query: Any, context: ContextTypes.DEFAULT_TYPE, data: str
) -> None:
    session = context.user_data.get("quiz")
    if not session or session.get("finished"):
        await query.answer("Начните новый тест командой /start.", show_alert=True)
        return

    try:
        _, _, raw_index, choice = data.split(":")
        index = int(raw_index)
    except (ValueError, TypeError):
        await query.answer("Не удалось распознать ответ.", show_alert=True)
        return

    if index != session["index"] or choice not in LETTERS:
        await query.answer("Этот вопрос уже закрыт.", show_alert=True)
        return

    await query.answer()
    questions = session["questions"]
    question = questions[index]
    correct = question["correct"]
    is_correct = choice == correct
    if is_correct:
        session["score"] += 1

    result = "✅ Верно!" if is_correct else "❌ Неверно."
    feedback = f"{result} Правильный ответ: {correct}. {question[correct]}"
    if question["explanation"]:
        feedback += f"\\n\\n{question['explanation']}"

    next_index = index + 1
    if next_index >= len(questions):
        session["finished"] = True
        feedback += (
            f"\\n\\nТест завершён. Ваш результат: "
            f"{session['score']} из {len(questions)}."
        )
        await query.edit_message_text(
            feedback,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("Начать снова", callback_data="quiz:start")]]
            ),
        )
        return

    await query.edit_message_text(feedback)
    session["index"] = next_index
    next_question = questions[next_index]
    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text=question_text(next_question, next_index, len(questions)),
        reply_markup=question_keyboard(next_question, next_index),
    )

async def callback_router(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    if query is None:
        return

    data = query.data or ""
    if data == "quiz:start":
        await begin_quiz(query, context)
    elif data.startswith("quiz:answer:"):
        await handle_answer(query, context, data)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    token = required_env("TELEGRAM_BOT_TOKEN")
    application = Application.builder().token(token).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CallbackQueryHandler(callback_router))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
