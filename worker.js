import bank from "./questions_ru.json";

const TOPICS = {
  games: ["🎮", "Игры"], science: ["🔬", "Наука"],
  music: ["🎵", "Музыка"], cinema: ["🎬", "Кино"],
};
const ANSWER_MS = 30_000;
const esc = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const label = user => user.username ? `@${user.username}` : [user.first_name, user.last_name].filter(Boolean).join(" ") || String(user.id);
const playerLink = p => `<a href="tg://user?id=${p.id}">${esc(p.name)}</a>`;
const button = (text, data) => ({ text, callback_data: data });
const shuffled = items => {
  const copy = [...items];
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy;
};

async function webhookKey(token) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST" || new URL(request.url).pathname !== "/telegram") {
      return new Response("Quiz bot is running");
    }
    if (!env.TELEGRAM_BOT_TOKEN) return new Response("Bot is not configured", { status: 503 });
    if (request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== await webhookKey(env.TELEGRAM_BOT_TOKEN)) {
      return new Response("Forbidden", { status: 403 });
    }
    let update;
    try { update = await request.json(); } catch { return new Response("Invalid JSON", { status: 400 }); }
    const chat = update.message?.chat || update.callback_query?.message?.chat;
    if (!chat || !["group", "supergroup"].includes(chat.type)) return new Response("OK");
    const room = env.QUIZ_ROOMS.get(env.QUIZ_ROOMS.idFromName(String(chat.id)));
    return room.fetch("https://room/update", { method: "POST", body: JSON.stringify(update) });
  },
};

export class QuizRoom {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
    this.queue = Promise.resolve();
  }

  serial(fn) {
    const result = this.queue.then(fn);
    this.queue = result.catch(() => {});
    return result;
  }

  async api(method, body) {
    const response = await fetch(`https://api.telegram.org/bot${this.env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const result = await response.json();
    if (!result.ok && !String(result.description).includes("message is not modified")) {
      throw new Error(`Telegram ${method} failed`);
    }
    return result.result;
  }

  send(chat, text, markup) {
    return this.api("sendMessage", { chat_id: chat, text, parse_mode: "HTML", ...(markup && { reply_markup: { inline_keyboard: markup } }) });
  }

  edit(game, text, markup) {
    return this.api("editMessageText", {
      chat_id: game.chat, message_id: game.message, text, parse_mode: "HTML",
      reply_markup: { inline_keyboard: markup || [] },
    });
  }

  async ack(id, text = "") {
    try { await this.api("answerCallbackQuery", { callback_query_id: id, text }); } catch {}
  }
  key(game, action) { return `q:${game.id}:${action}`; }
  row(game, text, action) { return [button(text, this.key(game, action))]; }
  save(game) { return this.ctx.storage.put("game", game); }
  players(game) { return Object.values(game.players); }
  scores(game) {
    return this.players(game).sort((a, b) => b.score - a.score || a.name.localeCompare(b.name))
      .map((p, i) => `${i + 1}. ${playerLink(p)} — <b>${p.score}</b>`).join("\n");
  }

  lobby(game) {
    const people = this.players(game).map((p, i) => `${i + 1}. ${playerLink(p)}`).join("\n");
    const text = `🎲 <b>Квиз на четверых</b>\n\nИгроки (${this.players(game).length}/4):\n${people}\n\n` +
      `Ведущий: ${playerLink(game.players[game.host])}\nТема: <b>${game.topic ? TOPICS[game.topic][1] : "не выбрана"}</b>\n` +
      "Ведущий выбирает тему и начинает игру от 2 игроков.";
    const rows = [this.row(game, "🙋 Присоединиться", "join"), this.row(game, "🚪 Покинуть лобби", "leave")];
    for (const [key, [emoji, title]] of Object.entries(TOPICS)) rows.push(this.row(game, `${emoji} ${title}`, `topic:${key}`));
    if (this.players(game).length >= 2 && game.topic) rows.push(this.row(game, "🚀 Начать игру", "start"));
    return [text, rows];
  }

  question(game) {
    const q = game.questions[game.index];
    const text = `❓ <b>Вопрос ${game.index + 1}/${game.questions.length}</b>\n\n${esc(q.question)}\n\n` +
      `Ответили: ${Object.keys(game.answers).length}/${this.players(game).length}\n⏱ На ответ — 30 секунд.`;
    const rows = q.options.map((o, i) => this.row(game, o, `answer:${i}:${game.index}`));
    rows.push(this.row(game, "🚪 Выйти из квиза", "leave"));
    return [text, rows];
  }

  async beginQuestion(game) {
    game.phase = "question";
    game.answers = {};
    game.deadline = Date.now() + ANSWER_MS;
    await this.save(game);
    await this.ctx.storage.setAlarm(game.deadline);
    await this.edit(game, ...this.question(game));
  }

  async resolve(game) {
    if (game.phase !== "question") return;
    await this.ctx.storage.deleteAlarm();
    const q = game.questions[game.index];
    for (const [id, choice] of Object.entries(game.answers)) {
      if (game.players[id] && choice === q.answer) game.players[id].score++;
    }
    const missing = this.players(game).filter(p => !(p.id in game.answers)).map(p => esc(p.name));
    let text = `✅ Правильный ответ: <b>${esc(q.options[q.answer])}</b>`;
    if (missing.length) text += `\n⌛ Не успели: ${missing.join(", ")}`;
    text += `\n\n📊 <b>Счёт</b>\n${this.scores(game)}`;
    if (game.index + 1 === game.questions.length) {
      const players = this.players(game).sort((a, b) => b.score - a.score);
      const winners = players.filter(p => p.score === players[0].score);
      text += `\n\n🏁 <b>Квиз завершён!</b>\n${winners.length === 1 ? "🏆 Победитель" : "🤝 Ничья"} — ${winners.map(playerLink).join(", ")}`;
      await this.ctx.storage.delete("game");
      await this.edit(game, text);
    } else {
      game.phase = "next";
      await this.save(game);
      await this.edit(game, text, [this.row(game, "➡️ Следующий вопрос", `next:${game.index}`), this.row(game, "🚪 Выйти из квиза", "leave")]);
    }
  }

  fetch(request) {
    return this.serial(async () => {
      const update = await request.json();
      const seen = await this.ctx.storage.get("seen") || [];
      if (seen.includes(update.update_id)) return new Response("OK");
      if (update.message) await this.command(update.message);
      if (update.callback_query) await this.callback(update.callback_query);
      await this.ctx.storage.put("seen", [...seen.slice(-99), update.update_id]);
      return new Response("OK");
    });
  }

  async command(message) {
    const command = message.text?.trim().match(/^\/(quiz|endquiz|help|start)(?:@\w+)?(?:\s|$)/i)?.[1]?.toLowerCase();
    if (!command || !message.from || message.from.is_bot) return;
    const chat = message.chat.id, user = message.from;
    const game = await this.ctx.storage.get("game");
    if (command === "help" || command === "start") {
      await this.send(chat, "🎲 Напишите /quiz, чтобы открыть лобби. Соберите 2–4 игроков, выберите тему и начните игру. Ведущий может закрыть её командой /endquiz.");
    } else if (command === "endquiz") {
      if (!game) await this.send(chat, "Активного квиза нет.");
      else if (String(user.id) !== game.host) await this.send(chat, "Закрыть квиз может ведущий.");
      else {
        await this.ctx.storage.deleteAlarm();
        await this.ctx.storage.delete("game");
        await this.edit(game, "🛑 <b>Ведущий закрыл квиз.</b> Можно начать новый командой /quiz.");
      }
    } else if (game) {
      await this.send(chat, "В группе уже идёт квиз. Ведущий может закрыть его командой /endquiz.");
    } else {
      const id = String(user.id);
      const fresh = { id: crypto.randomUUID(), chat, host: id, players: { [id]: { id, name: label(user), score: 0 } }, phase: "lobby", topic: null };
      const [text, rows] = this.lobby(fresh);
      const sent = await this.send(chat, text, rows);
      fresh.message = sent.message_id;
      await this.save(fresh);
    }
  }

  async callback(query) {
    const game = await this.ctx.storage.get("game");
    const parts = query.data?.split(":") || [];
    if (!game || parts[0] !== "q" || parts[1] !== game.id || query.message?.message_id !== game.message) {
      await this.ack(query.id, "Этот квиз уже закрыт."); return;
    }
    const action = parts[2], id = String(query.from.id);
    const player = game.players[id], count = () => this.players(game).length;
    if (action === "join") {
      if (game.phase !== "lobby" || player || count() >= 4) { await this.ack(query.id, "Присоединиться сейчас нельзя."); return; }
      game.players[id] = { id, name: label(query.from), score: 0 };
      await this.ack(query.id, "Ты в игре!");
      await this.save(game); await this.edit(game, ...this.lobby(game)); return;
    }
    if (!player) { await this.ack(query.id, "Ты не участвуешь в квизе."); return; }
    if (action === "leave") {
      delete game.players[id];
      if (game.answers) delete game.answers[id];
      await this.ack(query.id, "Ты вышел из квиза.");
      if (!count() || (game.phase !== "lobby" && count() < 2)) {
        await this.ctx.storage.deleteAlarm(); await this.ctx.storage.delete("game");
        await this.edit(game, "🚪 <b>Квиз закрыт</b> — недостаточно игроков."); return;
      }
      if (game.host === id) game.host = Object.keys(game.players)[0];
      await this.save(game);
      if (game.phase === "lobby") await this.edit(game, ...this.lobby(game));
      else if (game.phase === "question" && Object.keys(game.answers).length === count()) await this.resolve(game);
      else if (game.phase === "question") await this.edit(game, ...this.question(game));
      else await this.edit(game, `Раунд завершён.\n\n📊 <b>Счёт</b>\n${this.scores(game)}`, [this.row(game, "➡️ Следующий вопрос", `next:${game.index}`), this.row(game, "🚪 Выйти из квиза", "leave")]);
      return;
    }
    if (action === "topic" && game.phase === "lobby" && id === game.host && TOPICS[parts[3]]) {
      game.topic = parts[3]; await this.ack(query.id); await this.save(game); await this.edit(game, ...this.lobby(game)); return;
    }
    if (action === "start" && game.phase === "lobby" && id === game.host && count() >= 2 && game.topic) {
      game.questions = shuffled(bank.questions[game.topic]).slice(0, 10); game.index = 0;
      await this.ack(query.id, "Начинаем!"); await this.beginQuestion(game); return;
    }
    if (action === "answer" && game.phase === "question" && Number(parts[4]) === game.index && !(id in game.answers)) {
      if (Date.now() >= game.deadline) { await this.ack(query.id, "Время вышло."); await this.resolve(game); return; }
      const choice = Number(parts[3]);
      if (!Number.isInteger(choice) || choice < 0 || choice >= game.questions[game.index].options.length) { await this.ack(query.id); return; }
      game.answers[id] = choice;
      await this.ack(query.id, "Ответ принят!");
      await this.save(game);
      if (Object.keys(game.answers).length === count()) await this.resolve(game);
      else await this.edit(game, ...this.question(game));
      return;
    }
    if (action === "next" && game.phase === "next" && Number(parts[3]) === game.index) {
      game.index++; await this.ack(query.id); await this.beginQuestion(game); return;
    }
    await this.ack(query.id, "Действие сейчас недоступно.");
  }

  alarm() {
    return this.serial(async () => {
      const game = await this.ctx.storage.get("game");
      if (game?.phase === "question" && Date.now() >= game.deadline) await this.resolve(game);
    });
  }
}
