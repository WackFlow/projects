import { fullAccess } from "../../panel-access";
import type { MeData } from "../../panel-types";
import { ByokPanel, VirusTotalPanel } from "./ByokPanel";

export function LlmTab({ me }: { me: MeData }) {
  return (
    <>
      <div className="panel-header">
        <div>
          <h1>LLM-судья</h1>
          <p>
            Платформа не предоставляет свой ИИ. Организация оплачивает запросы напрямую поставщику.
            Без активного ключа обычные правила модерации продолжают работать.
          </p>
          <p>
            Текстовая модель оценивает спорные сообщения с учётом контекста и правил чата, а не
            заменяет фильтры и настройки санкций. Проверку изображений и стикеров (OCR) и
            расшифровку голоса (STT) включайте отдельно в правилах каждого чата после выбора
            моделей.
          </p>
        </div>
      </div>
      {me.org?.is_demo ? (
        <div className="banner banner-warn">
          Демо-организация: изменение настроек ИИ недоступно.
        </div>
      ) : me.org && fullAccess(me) ? (
        <>
          <ByokPanel key={me.org.id} />
          <VirusTotalPanel />
        </>
      ) : (
        <div className="banner banner-warn">Для настройки нужен полный доступ к организации.</div>
      )}
    </>
  );
}
