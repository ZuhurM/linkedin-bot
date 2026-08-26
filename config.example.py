# ============================================================
#  ШАБЛОН НАСТРОЕК — скопируй в config.py и заполни своими данными
#  (config.py в git не попадает: в нём ключи и пароль)
# ============================================================

ANTHROPIC_API_KEY = "sk-ant-..."

LINKEDIN_EMAIL    = "you@example.com"
LINKEDIN_PASSWORD = "..."

MY_NAME = "Имя"
MY_ROLE = "Business Analyst"

# Единственный источник фактов о кандидате для генератора писем.
# Модели запрещено выходить за пределы этого блока.
MY_PITCH = """
Business Analyst with 5+ years in ...
"""

MY_LINKEDIN_URL = "https://linkedin.com/in/your-profile/"

SEARCH_QUERIES  = ["Business Analyst"]
SEARCH_LOCATIONS = ["Dubai"]

# Остальные параметры (фильтры направления, лимиты, файлы)
# смотри в рабочем config.py — структура совпадает.
