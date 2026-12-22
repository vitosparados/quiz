import asyncio
import html
import logging
import os
from dataclasses import dataclass, field

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes


from question_bank import CATEGORIES, make_quiz_questions, question_pool_size
MAX_PLAYERS = 4
QUESTION_COUNT = 10
ANSWER_SECONDS = 30


@dataclass
class Player:
    user_id: int
    name: str
    score: int = 0


@dataclass
class Game:
    chat_id: int
    host_id: int
    players: dict[int, Player] = field(default_factory=dict)
    status: str = "lobby"
    category: str | None = None
    questions: list = field(default_factory=list)
    question_index: int = 0
    answers: dict[int, int] = field(default_factory=dict)
    awaiting_next: bool = False
    message_id: int | None = None
    timer_task: asyncio.Task | None = None


games: dict[int, Game] = {}


def display_name(user) -> str:
    return html.escape(f"@{user.username}" if user.username else (user.full_name or str(user.id)))


def player_name(user) -> str:
    return f"@{user.username}" if user.username else (user.full_name or str(user.id))


def lobby_text(game: Game) -> str:
    people = "\n".join(f"{i}. {display_name_for_player(p)}" for i, p in enumerate(game.players.values(), 1))
    if not people:
        people = "Пока никого нет — нажми кнопку ниже."
    return (
        "🎲 <b>Квиз на четверых</b>\n\n"
        f"Игроки ({len(game.players)}/{MAX_PLAYERS}):\n{people}\n\n"
        f"Ведущий: {display_name_for_player(game.players[game.host_id])}\n"
        f"Тема: <b>{CATEGORIES[game.category]['title'] if game.category else 'не выбрана'}</b>\n"
        "Ведущий выбирает тему и начинает игру от 2 игроков."
    )


def display_name_for_player(player: Player) -> str:
    return f'<a href="tg://user?id={player.user_id}">{html.escape(player.name)}</a>'


def lobby_keyboard(game: Game) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("🙋 Залетай", callback_data="join")]]
    rows.append([InlineKeyboardButton("🚪 Покинуть лобби", callback_data="leave")])
    rows.extend([[InlineKeyboardButton(f"{item['emoji']} {item['title']}", callback_data=f"topic:{key}")]
                 for key, item in CATEGORIES.items()])
    if len(game.players) >= 2 and game.category:
        rows.append([InlineKeyboardButton("🚀 Начать ебланить", callback_data="start")])
    return InlineKeyboardMarkup(rows)


def question_markup(game: Game) -> InlineKeyboardMarkup:
    question, options, _ = game.questions[game.question_index]
    rows = [
        [InlineKeyboardButton(option, callback_data=f"answer:{i}")]
        for i, option in enumerate(options)
    ]
    rows.append([InlineKeyboardButton("🚪 Выйти из квиза", callback_data="leave")])
    return InlineKeyboardMarkup(rows)


def scoreboard(game: Game) -> str:
    ordered = sorted(game.players.values(), key=lambda p: (-p.score, p.name.casefold()))
    return "\n".join(f"{i}. {display_name_for_player(p)} — <b>{p.score}</b>" for i, p in enumerate(ordered, 1))


async def quiz_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    if chat.type == "private":
        await update.message.reply_text("Добавь меня в группу и запусти там команду /quiz 🙂")
        return
    missing = [item["title"] for key, item in CATEGORIES.items() if question_pool_size(key) < 500]
    if missing:
        await update.message.reply_text(
            "База на 500 вопросов ещё не подготовлена. В папке бота запусти `py .\\prepare_questions.py`, "
            "дождись сообщения о сохранении базы и перезапусти бота.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return
    current = games.get(chat.id)
    if current and current.status in ("lobby", "playing"):
        await update.message.reply_text("В этой группе уже идёт квиз. Присоединяйтесь к лобби или дождитесь окончания. Ведущий может закрыть его командой /endquiz.")
        return
    game = Game(chat_id=chat.id, host_id=user.id)
    game.players[user.id] = Player(user.id, player_name(user))
    games[chat.id] = game
    sent = await update.message.reply_text(lobby_text(game), parse_mode=ParseMode.HTML, reply_markup=lobby_keyboard(game))
    game.message_id = sent.message_id


async def endquiz_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    game = games.get(chat.id)
    if not game:
        await update.message.reply_text("В этой группе нет активного квиза.")
        return
    if user.id != game.host_id:
        await update.message.reply_text("Досрочно закрыть квиз может ведущий.")
        return
    if game.timer_task:
        game.timer_task.cancel()
    game.status = "finished"
    games.pop(chat.id, None)
    await update.message.reply_text("🛑 Ведущий закрыл квиз. Можно начать новый командой /quiz.")


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat_id = query.message.chat_id
    game = games.get(chat_id)
    if not game:
        await query.answer("Это лобби уже закрыто.", show_alert=True)
        return
    user = query.from_user
    action = query.data

    if action == "join":
        if game.status != "lobby":
            await query.answer("Игра уже началась.", show_alert=True)
        elif user.id in game.players:
            await query.answer("Ты уже в лобби!")
        elif len(game.players) >= MAX_PLAYERS:
            await query.answer("Все 4 места заняты.", show_alert=True)
        else:
            await query.answer("Ты в игре!")
            game.players[user.id] = Player(user.id, player_name(user))
            await query.edit_message_text(lobby_text(game), parse_mode=ParseMode.HTML, reply_markup=lobby_keyboard(game))
        return

    if action == "leave":
        if game.status not in ("lobby", "playing"):
            await query.answer("Этот квиз уже закрыт.", show_alert=True)
        elif user.id not in game.players:
            await query.answer("Тебя нет в этом лобби.", show_alert=True)
        else:
            game.players.pop(user.id)
            game.answers.pop(user.id, None)
            if not game.players:
                if game.timer_task:
                    game.timer_task.cancel()
                game.status = "finished"
                games.pop(chat_id, None)
                await query.answer("Ты покинул квиз.")
                await query.edit_message_text("🚪 <b>Квиз закрыт</b> — все игроки вышли.", parse_mode=ParseMode.HTML)
                return
            if user.id == game.host_id:
                game.host_id = next(iter(game.players))
            await query.answer("Ты покинул квиз.")
            if game.status == "lobby":
                await query.edit_message_text(lobby_text(game), parse_mode=ParseMode.HTML, reply_markup=lobby_keyboard(game))
            elif len(game.players) < 2:
                if game.timer_task:
                    game.timer_task.cancel()
                game.status = "finished"
                games.pop(chat_id, None)
                await query.edit_message_text("🚪 <b>Квиз закрыт</b> — осталось меньше двух игроков.", parse_mode=ParseMode.HTML)
            elif game.awaiting_next:
                await query.edit_message_text(
                    "Раунд завершён.\n\n📊 <b>Счёт</b>\n" + scoreboard(game),
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("➡️ Следующий вопрос", callback_data="next")],
                        [InlineKeyboardButton("🚪 Выйти из квиза", callback_data="leave")],
                    ]),
                )
            elif len(game.answers) == len(game.players):
                await resolve_question(query.message, game, context)
            else:
                await refresh_question_status(query.message, game)
        return

    if action.startswith("topic:"):
        if game.status != "lobby":
            await query.answer("Игра уже началась.", show_alert=True)
        elif user.id != game.host_id:
            await query.answer("Тему выбирает ведущий.", show_alert=True)
        else:
            category = action.split(":", 1)[1]
            if category not in CATEGORIES:
                await query.answer("Неизвестная тема.", show_alert=True)
                return
            game.category = category
            await query.answer(f"Тема: {CATEGORIES[category]['title']}")
            await query.edit_message_text(lobby_text(game), parse_mode=ParseMode.HTML, reply_markup=lobby_keyboard(game))
        return

    if action == "start":
        if game.status != "lobby":
            return
        if user.id != game.host_id:
            await query.answer("Начать может тот, кто открыл лобби.", show_alert=True)
            return
        if len(game.players) < 2:
            await query.answer("Нужно хотя бы 2 игрока.", show_alert=True)
            return
        if not game.category:
            await query.answer("Сначала выбери тему.", show_alert=True)
            return
        if question_pool_size(game.category) < 500:
            await query.answer("Для этой темы не подготовлена база из 500 вопросов.", show_alert=True)
            return
        await query.answer("Начинаем!")
        game.status = "playing"
        game.questions = make_quiz_questions(game.category, QUESTION_COUNT)
        game.question_index = 0
        await send_question(query.message, game, context)
        return

    if action.startswith("answer:"):
        if game.status != "playing" or user.id not in game.players:
            await query.answer("Ты не участвуешь в этой игре.", show_alert=True)
            return
        if user.id in game.answers:
            await query.answer("Ответ уже принят!")
            return
        if game.awaiting_next:
            await query.answer("Раунд уже завершён.")
            return
        try:
            choice = int(action.split(":", 1)[1])
        except ValueError:
            return
        game.answers[user.id] = choice
        await query.answer("Ответ принят!")
        if len(game.answers) == len(game.players):
            await resolve_question(query.message, game, context)
        else:
            await refresh_question_status(query.message, game)
        return

    if action == "next" and game.status == "playing":
        if user.id not in game.players:
            await query.answer("Ты не участвуешь в этой игре.", show_alert=True)
            return
        if not game.awaiting_next:
            await query.answer("Сначала дождитесь ответов.")
            return
        await query.answer()
        game.question_index += 1
        game.answers.clear()
        game.awaiting_next = False
        if game.question_index >= len(game.questions):
            game.status = "finished"
            games.pop(chat_id, None)
            top_score = max(player.score for player in game.players.values())
            winners = [player for player in game.players.values() if player.score == top_score]
            if len(winners) == 1:
                winner_text = f"🏆 А разъебал: {display_name_for_player(winners[0])} — <b>{top_score}</b> очков!"
            else:
                names = ", ".join(display_name_for_player(player) for player in winners)
                winner_text = f"🤝 Ничья! Лидеры: {names} — по <b>{top_score}</b> очков."
            await query.edit_message_text("🏁 <b>Квиз завершён!</b>\n" + winner_text + "\n\n" + scoreboard(game), parse_mode=ParseMode.HTML)
        else:
            await send_question(query.message, game, context)


async def send_question(message, game: Game, context: ContextTypes.DEFAULT_TYPE) -> None:
    if game.timer_task:
        game.timer_task.cancel()
    question, _, _ = game.questions[game.question_index]
    text = (f"❓ <b>Вопрос {game.question_index + 1}/{len(game.questions)}</b>\n\n{html.escape(question)}"
            f"\n\nОтветили: 0/{len(game.players)}\n⏱ На ответ — {ANSWER_SECONDS} секунд.")
    await message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=question_markup(game))
    game.timer_task = asyncio.create_task(question_timeout(message, game, context))


async def refresh_question_status(message, game: Game) -> None:
    question, _, _ = game.questions[game.question_index]
    text = (f"❓ <b>Вопрос {game.question_index + 1}/{len(game.questions)}</b>\n\n{html.escape(question)}"
            f"\n\nОтветили: {len(game.answers)}/{len(game.players)}\n⏱ На ответ — {ANSWER_SECONDS} секунд.")
    await message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=question_markup(game))


async def question_timeout(message, game: Game, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await asyncio.sleep(ANSWER_SECONDS)
        if game.status == "playing" and len(game.answers) < len(game.players):
            await resolve_question(message, game, context, timed_out=True)
    except asyncio.CancelledError:
        pass


async def resolve_question(message, game: Game, context: ContextTypes.DEFAULT_TYPE, timed_out: bool = False) -> None:
    if game.awaiting_next:
        return
    game.awaiting_next = True
    if game.timer_task and game.timer_task is not asyncio.current_task():
        game.timer_task.cancel()
    question, options, correct = game.questions[game.question_index]
    for user_id, choice in game.answers.items():
        if choice == correct:
            game.players[user_id].score += 1
    lines = [f"✅ Правильный ответ: <b>{html.escape(options[correct])}</b>"]
    if timed_out:
        missed = [p.name for p in game.players.values() if p.user_id not in game.answers]
        if missed:
            lines.append("⌛ Не успели: " + ", ".join(html.escape(name) for name in missed))
    lines.append("\n📊 <b>Счёт</b>\n" + scoreboard(game))
    lines.append(f"\nОтветили: {len(game.answers)}/{len(game.players)}")
    if game.question_index + 1 >= len(game.questions):
        game.status = "finished"
        games.pop(game.chat_id, None)
        top_score = max(player.score for player in game.players.values())
        winners = [player for player in game.players.values() if player.score == top_score]
        if len(winners) == 1:
            winner_text = f"🏆 А разъебал: {display_name_for_player(winners[0])} — <b>{top_score}</b> очков!"
        else:
            names = ", ".join(display_name_for_player(player) for player in winners)
            winner_text = f"🤝 Ничья! Лидеры: {names} — по <b>{top_score}</b> очков."
        lines.append("\n🏁 <b>Квиз завершён!</b>")
        lines.append(winner_text)
        await message.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return
    await message.edit_text("\n".join(lines), parse_mode=ParseMode.HTML,
                            reply_markup=InlineKeyboardMarkup([
                                [InlineKeyboardButton("➡️ Следующий вопрос", callback_data="next")],
                                [InlineKeyboardButton("🚪 Выйти из квиза", callback_data="leave")],
                            ]))


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "🎲 Квиз для компании\n\n"
        "1. Добавьте бота в группу.\n"
        "2. Напишите /quiz — автор команды станет ведущим.\n"
        "3. До трёх друзей нажимают «Присоединиться».\n"
        "4. Ведущий нажимает «Начать игру».\n\n"
        "Игра рассчитана на 2–4 игроков. Ведущий выбирает тему: игры, наука, музыка или кино. В каждой теме 500 вопросов; в игре бот случайно выбирает 10 без повторов. На ответ даётся 30 секунд. За правильный ответ — 1 очко."
    )


async def register_bot_commands(application: Application) -> None:
    await application.bot.set_my_commands([
        BotCommand("start", "Показать правила"),
        BotCommand("help", "Показать правила"),
        BotCommand("quiz", "Запустить квиз в группе"),
        BotCommand("endquiz", "Закрыть квиз (ведущий)"),
    ])


def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Укажи токен в переменной TELEGRAM_BOT_TOKEN. См. README.md")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    application = Application.builder().token(token).post_init(register_bot_commands).build()
    application.add_handler(CommandHandler("start", help_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("quiz", quiz_command))
    application.add_handler(CommandHandler("endquiz", endquiz_command))
    application.add_handler(CallbackQueryHandler(callback_handler))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
