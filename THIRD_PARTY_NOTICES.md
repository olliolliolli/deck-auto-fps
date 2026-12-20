# Сторонні компоненти / Third-party notices

Сам AutoFPS поширюється за BSD-3-Clause (файл `LICENSE`). Нижче — чужі проєкти й дані, з якими він працює. Відомості про ліцензії звірено з репозиторіями на 2026-12-20.

## Що AutoFPS НЕ перепоширює

AutoFPS не містить файлів HelixSR, OptiScaler, REFramework, Nexus Launcher і MAKO. Він лише завантажує офіційний реліз з GitHub на пристрій гравця (з перевіркою контрольної суми), а ігрові файли змінює тільки на цьому пристрої. Оригінальні файли гри зберігаються й повертаються при вимкненні.

## HelixSR (HLX FSR 4 Lite)

- Автор: lonewolf0622. Проєкт: <https://github.com/lonewolf0622/HelixSR>
- Ліцензія: HelixSR Freeware License, <https://github.com/lonewolf0622/HelixSR/blob/main/LICENSE>
- Головні умови: безкоштовне користування на своїх комп'ютерах; перепоширення лише без змін, повним офіційним релізом і безкоштовно; зміни, похідні роботи й зворотна розробка заборонені; проєкт незалежний і не афілійований з AMD чи NVIDIA.
- Як це робить AutoFPS: завантажує повний офіційний реліз, не змінює його, копіює файли в теку гри, оригінальні файли гри зберігає й повертає. Налаштування `helixsr.ini` ліцензія змінами не вважає.
- Окремі частини за власними ліцензіями (за даними репозиторію): HelixSR Scaler — GPL-3.0 (<https://github.com/lonewolf0622/HelixSR-Scaler>); AMD FidelityFX — MIT.
- Назва «FSR 4.1.x Lite» на сторінці проєкту не зустрічається: у ній вказано «AMD FSR 4 Lite (FSR 4.1.2)».

## OptiScaler

- GPL-3.0: <https://github.com/optiscaler/OptiScaler> (ліцензія: <https://github.com/optiscaler/OptiScaler/blob/master/LICENSE>)
- Іде у складі релізу HelixSR. AutoFPS його не змінює.

## REFramework

- MIT, praydog: <https://github.com/praydog/REFramework> (ліцензія: <https://github.com/praydog/REFramework/blob/master/LICENSE>)
- Для ігор Capcom на RE Engine; завантажується з офіційного релізу.

## Nexus Launcher

- Автор: domsvoboda. <https://github.com/domsvoboda/nexus-launcher>
- Ліцензія лаунчера: MIT (за README репозиторію), <https://github.com/domsvoboda/nexus-launcher/blob/main/LICENSE>. Складники всередині (Nexus Backend — GPLv3, FFmpeg та інші) мають свої ліцензії.
- Неофіційний клієнт Xbox / Game Pass, не афілійований з Microsoft. Завантажується з офіційного релізу лише на вимогу гравця. Обліковий запис і ліцензії на ігри потрібні свої.

## MAKO - Frame Generation

- Автор: eugeniosegala. <https://github.com/eugeniosegala/MAKO>
- GPL-3.0-or-later (за README та значком репозиторію), <https://github.com/eugeniosegala/MAKO/blob/main/LICENSE.md>
- AutoFPS лише викликає його через Decky і не містить його коду. Встановлюється через Decky (магазин або Install from URL з офіційного релізу).

## Дані PCGamingWiki

- Файл `defaults/bin/game_facts.json` (так само `defaults/bin/config_paths.json`) зібрано зі сторінок [PCGamingWiki](https://www.pcgamingwiki.com). Автори: PCGamingWiki contributors.
- Ліцензія: Creative Commons Attribution-NonCommercial-ShareAlike 3.0 Unported (CC BY-NC-SA 3.0), <https://creativecommons.org/licenses/by-nc-sa/3.0/>. Умови сайту: <https://www.pcgamingwiki.com/wiki/PCGamingWiki:Copyrights>.
- Дані змінено: відібрано лише потрібні поля (рушій, DirectX/Vulkan, апскейлери, генерація кадрів, античит, шляхи налаштувань), шляхи перетворено на відносні в префіксі Proton. Станом на 2026-11-21.
- Ці файли даних поширюються на тих самих умовах (CC BY-NC-SA 3.0), див. `defaults/bin/config_paths-LICENSE.txt`. Код плагіна — окремо, BSD-3-Clause.

## Бібліотеки інтерфейсу

- Decky Loader (<https://github.com/SteamDeckHomebrew/decky-loader>) — плагін працює під ним.
- `@decky/ui` і `@decky/api` — LGPL-2.1 (за `package.json` пакетів), <https://github.com/SteamDeckHomebrew/decky-frontend-lib>.
- `react-icons` — MIT, <https://github.com/react-icons/react-icons>.
