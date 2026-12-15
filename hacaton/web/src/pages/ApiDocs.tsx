import { useEffect } from "react";
import { Link } from "react-router-dom";
import { CopyButton } from "../components/CopyButton";
import { useBrandLinks } from "../useBrand";

const API_ORIGIN = "https://easycontur.cloud-ip.cc";

const CHECK_CURL = `curl -X POST ${API_ORIGIN}/api/v1/check \\
  -H "Content-Type: application/json" \\
  -H "X-API-Key: ec_live_..." \\
  -d '{
    "text": "Срочно! Аккаунт Госуслуг заблокирован, перейдите на gosuslugi-pay.ru и укажите код из СМС",
    "platform": "telegram",
    "use_llm": true
  }'`;

const CHECK_REQUEST = `{
  "text": "Срочно! Аккаунт Госуслуг заблокирован, перейдите на gosuslugi-pay.ru и укажите код из СМС",
  "platform": "telegram",
  "use_llm": true,
  "review_threshold": 40,
  "block_threshold": 70
}`;

const CHECK_RESPONSE = `{
  "verdict": "block",
  "action": "block",
  "score": 92,
  "category": "PHISHING",
  "categories": ["PHISHING"],
  "explanation": "Подозрительный домен-двойник и запрос кода из СМС",
  "layers": ["L0", "L1"],
  "llm_used": false,
  "tokens_saved": 780,
  "latency_ms": 18
}`;

const INGEST_CURL = `curl -X POST ${API_ORIGIN}/api/v1/ingest \\
  -H "Content-Type: application/json" \\
  -H "X-API-Key: ec_live_..." \\
  -d '{
    "type": "message",
    "platform": "telegram",
    "chat": { "platform": "telegram", "external_id": "-1001234567890", "title": "Сообщество" },
    "user": { "id": "42", "username": "ivan", "name": "Иван" },
    "message": {
      "id": "101",
      "text": "Купи курс, пиши в личку, оплата картой на дропа"
    }
  }'`;

const INGEST_REQUEST = `{
  "type": "message",
  "platform": "telegram",
  "chat": {
    "platform": "telegram",
    "external_id": "-1001234567890",
    "title": "Сообщество"
  },
  "user": { "id": "42", "username": "ivan", "name": "Иван" },
  "message": {
    "id": "101",
    "text": "Купи курс, пиши в личку, оплата картой на дропа"
  }
}`;

const INGEST_RESPONSE = `{
  "verdict": "review",
  "action": "review",
  "score": 58,
  "category": "SCAM",
  "categories": ["SCAM"],
  "incident_id": 157,
  "layer": "L2",
  "actions": [
    { "type": "notify_admins", "params": { "incident_id": 157 } }
  ],
  "trace": { "L0": {}, "L1": {}, "L2": { "status": "ok" } },
  "latency_ms": 640,
  "llm_used": true,
  "tokens_saved": 0
}`;

interface CodeBlockProps {
  title: string;
  code: string;
  language?: string;
}

function CodeBlock({ title, code }: CodeBlockProps) {
  return (
    <div className="code-card">
      <div className="code-card-head">
        <span>{title}</span>
        <CopyButton value={code} className="btn btn-ghost btn-small" />
      </div>
      <pre className="api-pre">{code}</pre>
    </div>
  );
}

export function ApiDocs() {
  const links = useBrandLinks();

  useEffect(() => {
    document.title = `API — ${links.brandName}`;
  }, [links.brandName]);

  return (
    <main>
      <section className="container page-head">
        <span className="eyebrow">API · v1</span>
        <h1>Документация для разработчиков</h1>
        <p>
          Два основных эндпоинта: проверка текста без санкций и приём событий из мессенджеров.
          Подробнее о приватности и лицензиях — в разделе <Link to="/security">Безопасность</Link>.
        </p>
      </section>

      <section className="container section-tight">
        <div className="api-card">
          <h2>Авторизация</h2>
          <p>
            Ключи создаются в консоли: <Link to="/app/settings">Настройки → API-ключи</Link>. Ключ
            передаётся в заголовке <code>X-API-Key</code>. Для <code>POST /api/v1/ingest</code>{" "}
            нужен scope <code>ingest</code>, для <code>POST /api/v1/check</code> — scope{" "}
            <code>check</code>. Эндпоинт <code>/api/v1/check</code> также доступен без ключа с
            ограничением по частоте запросов.
          </p>
          <pre className="api-pre">X-API-Key: ec_live_...</pre>
        </div>

        <div className="api-grid">
          <div className="api-card">
            <span className="eyebrow">POST /api/v1/check</span>
            <h2>Проверка текста</h2>
            <p>
              Возвращает вердикт, действие, категории, трассировку и оценку экономии токенов.
              Санкции не исполняются.
            </p>
            <CodeBlock title="curl" code={CHECK_CURL} />
            <CodeBlock title="JSON-запрос" code={CHECK_REQUEST} />
            <CodeBlock title="JSON-ответ" code={CHECK_RESPONSE} />
          </div>

          <div className="api-card">
            <span className="eyebrow">POST /api/v1/ingest</span>
            <h2>Приём события</h2>
            <p>
              Принимает событие мессенджера и возвращает действия для адаптера, вердикт, номер
              инцидента, трассировку и метрики.
            </p>
            <CodeBlock title="curl" code={INGEST_CURL} />
            <CodeBlock title="JSON-запрос (Event)" code={INGEST_REQUEST} />
            <CodeBlock title="JSON-ответ (EventResponse)" code={INGEST_RESPONSE} />
          </div>
        </div>
      </section>
    </main>
  );
}
