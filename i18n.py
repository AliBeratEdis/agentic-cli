from config import load_user_config, save_user_config

STRINGS = {
    "en": {
        "welcome_title": "Arch Autonomous Multi-Specialist Studio",
        "ask_workspace": "Workspace directory path to grant access:",
        "active_workspace": "Active Workspace Directory:",
        "select_mode": "Select model execution mode:",
        "mode_local": "1. 100% Free & Local (Gemma4 + Qwen3:4b + Qwen2.5-Coder + FLUX.2)",
        "mode_hybrid": "2. Hybrid Mode (Architect: Paid API | Companion, Code & Visual: Local)",
        "mode_paid": "3. Full Paid Performance (GPT-6 + Claude Opus 5.5 + GPT Image)",
        "menu_lang": "4. Select Language / Dil Secin (English / Turkce)",
        "menu_exit": "5. Exit application",
        "how_to_start": "How would you like to start?",
        "start_chat": "1. Chat with Companion first to gather requirements",
        "start_direct": "2. Provide idea directly to build Spec + Architecture Plan",
        "start_revise": "3. Revise an existing project (Analyze & chat with Companion first)",
        "companion_active": "Companion Active (Press empty Enter when done to hand off)",
        "revision_active": "Revision Companion Active (Workspace analyzed - press empty Enter when done)",
        "you_prompt": "You (Empty Enter to proceed):",
        "direct_idea_prompt": "Enter the main idea or task to execute:",
        "direct_idea_warn": "Please enter a task or idea since there is no prior chat.",
        "chat_lang_instruction": "Respond in concise, direct English during chat as a pragmatic technical co-founder.",
        "confirm_exec": "Run specialist models according to this plan?",
        "confirm_run_scripts": "Run generated Python files as a smoke test? (executes code on your machine)",
        "next_action": "Project is ready for testing ({workspace}). What would you like to do next?",
        "next_new": "2. Start a new project session",
        "confirm_exit_q": "Do you want to exit the application?",
        "exiting": "Exiting application...",
        "force_exit": "Forcing exit...",
        "interrupted_plan": "Architectural planning interrupted.",
        "interrupted_chat": "Response generation interrupted."
    },
    "tr": {
        "welcome_title": "Arch Otonom Coklu-Uzman Studyosu",
        "ask_workspace": "Erisim izni verilecek klasor yolu:",
        "active_workspace": "Aktif Calisma Dizini:",
        "select_mode": "Model calisma modunu sec:",
        "mode_local": "1. Tamamen Ucretsiz & Yerel (Gemma4 + Qwen3:4b + Qwen2.5-Coder + FLUX.2)",
        "mode_hybrid": "2. Hibrit Mod (Mimar: Parali API | Eslikci, Kod & Gorsel: Yerel)",
        "mode_paid": "3. Full Parali Performans (GPT-6 + Claude Opus 5.5 + GPT Image)",
        "menu_lang": "4. Dil Secin / Select Language (Turkce / English)",
        "menu_exit": "5. Uygulamadan cik",
        "how_to_start": "Nasil baslamak istersin?",
        "start_chat": "1. Once Konusma Eslikcisi ile sohbet ederek gereksinimleri cikar",
        "start_direct": "2. Dogrudan fikrimi verip Gereksinim Listesi + Mimari Plan olustur",
        "start_revise": "3. Mevcut projeyi revize et (Once Eslikci ile analiz et & konus)",
        "companion_active": "Konusma Eslikcisi Aktif (Bitirip gecmek icin bos Enter'a bas)",
        "revision_active": "Revizyon Eslikcisi Aktif (Mevcut dosyalar okundu - bitince bos Enter'a bas)",
        "you_prompt": "Sen (Devam etmek icin bos Enter):",
        "direct_idea_prompt": "Uygulanacak ana fikri veya gorevi yaz:",
        "direct_idea_warn": "Sohbet gecmisi olmadigi icin lutfen bir gorev veya fikir girin.",
        "chat_lang_instruction": "Respond in concise, direct Turkish during chat as a pragmatic technical co-founder.",
        "confirm_exec": "Bu plana gore uzman modeller calistirilsin mi?",
        "confirm_run_scripts": "Uretilen Python dosyalari duman testi icin calistirilsin mi? (kod bilgisayarinda calisir)",
        "next_action": "Proje test edilmeye hazir ({workspace}). Ne yapmak istersin?",
        "next_new": "2. Yeni bir proje oturumu baslat",
        "confirm_exit_q": "Uygulamadan cikmak istiyor musunuz?",
        "exiting": "Uygulamadan cikiliyor...",
        "force_exit": "Zorunlu cikis yapiliyor...",
        "interrupted_plan": "Mimari planlama durduruldu.",
        "interrupted_chat": "Yanit uretimi durduruldu."
    }
}

CURRENT_LANG = load_user_config().get("language", "en")
if CURRENT_LANG not in STRINGS:
    CURRENT_LANG = "en"


def set_language(lang: str):
    global CURRENT_LANG
    if lang in STRINGS:
        CURRENT_LANG = lang
        save_user_config({"language": lang})


def t(key: str, **kwargs) -> str:
    text = STRINGS.get(CURRENT_LANG, STRINGS["en"]).get(key, key)
    return text.format(**kwargs) if kwargs else text
