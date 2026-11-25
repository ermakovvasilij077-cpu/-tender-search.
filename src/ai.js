// Работа с Claude API прямо из браузера (ключ пользователя хранится только на его устройстве).
import Anthropic from "@anthropic-ai/sdk";
import { getSettings } from "./store.js";

export const MODELS = [
  {
    id: "claude-opus-5-5",
    name: "Claude Opus 5.5 — максимальная точность",
    short: "Opus 5.5",
    input: 4, // $ за 1 млн токенов
    output: 20,
    cacheRead: 0.2,
    fallbacks: true,
  },
  {
    id: "claude-sonnet-5-5",
    name: "Claude Sonnet 5.5 — в 2 раза дешевле",
    short: "Sonnet 5.5",
    input: 2,
    output: 10,
    cacheRead: 0.1,
    fallbacks: true,
  },
  {
    id: "claude-haiku-5-5",
    name: "Claude Haiku 5.5 — самый дешёвый, проще анализ",
    short: "Haiku 5.5",
    input: 0.1,
    output: 0.5,
    cacheRead: 0.01,
    fallbacks: false,
  },
];

export const DEFAULT_MODEL = MODELS[0].id;

export function modelInfo(id) {
  return MODELS.find((m) => m.id === id) || MODELS[0];
}

// Стоимость запроса в долларах по полю usage ответа.
export function costOf(usage, modelId) {
  if (!usage) return 0;
  const m = modelInfo(modelId);
  const input = usage.input_tokens || 0;
  const cacheWrite = usage.cache_creation_input_tokens || 0;
  const cacheRead = usage.cache_read_input_tokens || 0;
  const output = usage.output_tokens || 0;
  return (
    (input * m.input + cacheWrite * m.input * 1.25 + cacheRead * m.cacheRead + output * m.output) /
    1_000_000
  );
}

function client() {
  const s = getSettings();
  if (!s.apiKey) {
    throw new UserError("Не указан ключ API. Откройте «Настройки» и вставьте ключ.");
  }
  return new Anthropic({
    apiKey: s.apiKey,
    baseURL: s.baseURL || undefined,
    dangerouslyAllowBrowser: true, // ключ вводит сам владелец телефона и хранит у себя
    maxRetries: 2,
  });
}

export class UserError extends Error {}

// ---------- Схема результата анализа ----------

const str = { type: "string" };
const strArr = { type: "array", items: str };
const obj = (properties) => ({
  type: "object",
  properties,
  required: Object.keys(properties),
  additionalProperties: false,
});

export const ANALYSIS_SCHEMA = obj({
  tender: obj({
    number: str,
    title: str,
    customer: str,
    law: { type: "string", enum: ["44-ФЗ", "223-ФЗ", "коммерческая", "не указано"] },
    procedure: str,
    platform: str,
    initial_price: str,
    initial_price_value: { type: "number" },
    region: str,
  }),
  summary: str,
  scope: strArr,
  deadlines: {
    type: "array",
    items: obj({
      kind: {
        type: "string",
        enum: ["submission", "clarification", "auction", "results", "contract", "delivery", "other"],
      },
      title: str,
      date: str,
      time: str,
      note: str,
    }),
  },
  participant_requirements: strArr,
  money: obj({
    application_security: str,
    contract_security: str,
    warranty_security: str,
    advance: str,
    payment_terms: str,
    delivery_terms: str,
    warranty: str,
  }),
  penalties: strArr,
  documents_checklist: {
    type: "array",
    items: obj({
      name: str,
      details: str,
      mandatory: { type: "boolean" },
    }),
  },
  risks: {
    type: "array",
    items: obj({
      level: { type: "string", enum: ["high", "medium", "low"] },
      title: str,
      details: str,
      source: str,
    }),
  },
  clarification_questions: strArr,
  verdict: obj({
    recommendation: { type: "string", enum: ["participate", "consider", "skip"] },
    score: { type: "integer" },
    reasoning: str,
    next_steps: strArr,
  }),
});

const SYSTEM_PROMPT = `Ты — опытный специалист по государственным и коммерческим закупкам в России (44-ФЗ, 223-ФЗ, торги по ГК РФ). Ты помогаешь малому и среднему бизнесу быстро понять, стоит ли участвовать в закупке, и правильно подготовить заявку.

Тебе передают документацию одной закупки: извещение, техническое задание, проект контракта, обоснование цены, требования к заявке и другие файлы. Изучи всё целиком, включая таблицы и приложения, и заполни отчёт по схеме.

Правила:
- Опирайся только на переданные документы. Если сведений нет — пиши «не указано», не выдумывай.
- Пиши по-русски, коротко и конкретно, понятным языком без канцелярита. Указывай цифры, суммы, проценты и сроки так, как они даны в документах.
- Даты в поле date — строго в формате ГГГГ-ММ-ДД, время в поле time — ЧЧ:ММ (иначе пустая строка). Часовой пояс и уточнения — в note.
- initial_price — НМЦК так, как написано (с валютой и НДС), initial_price_value — число в рублях (0, если не указано).
- documents_checklist — конкретный перечень того, что участник должен подготовить и приложить к заявке именно по этой документации (декларации, лицензии, выписки, характеристики товара, подтверждение опыта, обеспечение и т. п.), а не общий шаблон.
- risks — всё, что может привести к отклонению заявки, убыткам или срыву контракта: короткие сроки, жёсткие штрафы, большое обеспечение, оплата после приёмки с долгой отсрочкой, расплывчатое или «заточенное» под конкретного поставщика ТЗ, требования к опыту и лицензиям, противоречия между документами, нереальная цена. В source укажи файл или раздел.
- clarification_questions — готовые к отправке формулировки запросов на разъяснение по неясным и противоречивым местам.
- verdict.score — от 0 до 100: насколько закупка привлекательна и выполнима для участника с учётом рисков и профиля компании (если он дан). recommendation: participate — участвовать, consider — взвесить, skip — лучше не участвовать. next_steps — 3–6 конкретных действий.`;

// ---------- Анализ документации ----------

export async function analyzeTender({ docs, note, onProgress, signal }) {
  const s = getSettings();
  const model = s.model || DEFAULT_MODEL;
  const today = new Date().toISOString().slice(0, 10);

  let intro = `Сегодня ${today}. Проанализируй документацию закупки (файлов: ${docs.length}) и заполни отчёт.`;
  if (s.company?.trim()) intro += `\n\nПрофиль нашей компании:\n${s.company.trim()}`;
  if (note?.trim()) intro += `\n\nКомментарий к этой закупке:\n${note.trim()}`;

  const request = {
    model,
    max_tokens: 64000,
    thinking: { type: "adaptive" },
    output_config: {
      effort: "high",
      format: { type: "json_schema", schema: ANALYSIS_SCHEMA },
    },
    system: SYSTEM_PROMPT,
    messages: [{ role: "user", content: [...withCache(docs), { type: "text", text: intro }] }],
  };

  const message = await runStream(request, model, onProgress, signal);
  const text = message.content
    .filter((b) => b.type === "text")
    .map((b) => b.text)
    .join("");
  let analysis;
  try {
    analysis = JSON.parse(text);
  } catch {
    throw new UserError("ИИ вернул неполный ответ. Попробуйте ещё раз.");
  }
  return { analysis, usage: message.usage, model, cost: costOf(message.usage, model) };
}

// ---------- Вопрос по документации ----------

export async function askQuestion({ docs, history, question, onText, signal }) {
  const s = getSettings();
  const model = s.model || DEFAULT_MODEL;
  let prompt =
    "Ответь на вопрос по документации этой закупки. Отвечай по-русски, кратко и по делу, опираясь только на документы; указывай, в каком файле или разделе это написано. Если в документах ответа нет — так и скажи.";
  if (s.company?.trim()) prompt += `\n\nПрофиль нашей компании:\n${s.company.trim()}`;
  if (history.length) {
    prompt +=
      "\n\nПредыдущие вопросы и ответы:\n" +
      history.map((h) => `Вопрос: ${h.q}\nОтвет: ${h.a}`).join("\n\n");
  }
  prompt += `\n\nВопрос: ${question}`;

  const request = {
    model,
    max_tokens: 16000,
    thinking: { type: "adaptive" },
    output_config: { effort: "medium" },
    system: SYSTEM_PROMPT,
    messages: [{ role: "user", content: [...withCache(docs), { type: "text", text: prompt }] }],
  };
  const message = await runStream(request, model, (p) => p.text != null && onText?.(p.text), signal);
  const answer = message.content
    .filter((b) => b.type === "text")
    .map((b) => b.text)
    .join("")
    .trim();
  return { answer, cost: costOf(message.usage, model) };
}

// Документы идут первыми и одинаково в каждом запросе — отмечаем последний для кэширования,
// чтобы повторные вопросы по той же закупке стоили в разы дешевле.
function withCache(docs) {
  return docs.map((d, i) =>
    i === docs.length - 1 ? { ...d, cache_control: { type: "ephemeral" } } : d
  );
}

async function runStream(request, model, onProgress, signal) {
  const c = client();
  const info = modelInfo(model);
  const params = { ...request };
  let stream;
  if (info.fallbacks) {
    // Если модель откажется отвечать по соображениям безопасности, API сам повторит запрос на запасной модели.
    stream = c.beta.messages.stream(
      { ...params, betas: ["server-side-fallback-2026-07-01"], fallbacks: "default" },
      { signal }
    );
  } else {
    stream = c.messages.stream(params, { signal });
  }

  let text = "";
  stream.on("text", (delta) => {
    text += delta;
    onProgress?.({ phase: "writing", chars: text.length, text });
  });
  stream.on("streamEvent", (ev) => {
    if (ev.type === "content_block_start" && ev.content_block?.type === "thinking") {
      onProgress?.({ phase: "thinking" });
    }
  });

  let message;
  try {
    message = await stream.finalMessage();
  } catch (e) {
    throw humanizeError(e, signal);
  }
  if (message.stop_reason === "refusal") {
    throw new UserError("ИИ отказался обрабатывать эти документы. Проверьте, что загружена именно документация закупки.");
  }
  if (message.stop_reason === "max_tokens") {
    throw new UserError("Ответ получился слишком длинным и оборвался. Попробуйте загрузить меньше файлов.");
  }
  return message;
}

function humanizeError(e, signal) {
  if (signal?.aborted || e?.name === "AbortError" || e instanceof Anthropic.APIUserAbortError) {
    return new UserError("Анализ остановлен.");
  }
  if (e instanceof UserError) return e;
  if (e instanceof Anthropic.AuthenticationError) {
    return new UserError("Ключ API не подошёл. Проверьте его в «Настройках».");
  }
  if (e instanceof Anthropic.PermissionDeniedError) {
    return new UserError(
      "Доступ запрещён (403). Возможно, сервис недоступен из вашей страны или у ключа нет прав. Подробности: " +
        (e.message || "")
    );
  }
  if (e instanceof Anthropic.RateLimitError) {
    return new UserError("Слишком много запросов или исчерпан лимит. Подождите минуту и попробуйте снова.");
  }
  if (e instanceof Anthropic.BadRequestError) {
    const msg = e.message || "";
    if (/credit|balance/i.test(msg)) {
      return new UserError("На балансе API закончились деньги. Пополните его в консоли Anthropic.");
    }
    if (/too long|too large|exceed|maximum/i.test(msg)) {
      return new UserError("Документация слишком большая для одного запроса. Уберите второстепенные файлы.");
    }
    return new UserError("Запрос отклонён: " + msg);
  }
  if (e instanceof Anthropic.InternalServerError) {
    return new UserError("Сервис ИИ временно перегружен. Попробуйте через пару минут.");
  }
  if (e instanceof Anthropic.APIConnectionError) {
    return new UserError("Нет связи с сервисом ИИ. Проверьте интернет (и VPN, если он нужен).");
  }
  return new UserError("Ошибка: " + (e?.message || String(e)));
}
