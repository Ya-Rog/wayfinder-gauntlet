# Атрибуция и сторонние источники

Wayfinder Gauntlet — самостоятельная производная система. Она не является официальным проектом авторов перечисленных ниже источников и не заявляет совместимость с ними.

## Gauntlet Loop и Claude-of-Duty

Цикл «разделить → создать → независимо сравнить → исправить» основан на открытом запросе Gauntlet Loop Мэтта Шумера:

- [репозиторий Claude-of-Duty](https://github.com/mshumer/Claude-of-Duty);
- [исходный prompt.md](https://github.com/mshumer/Claude-of-Duty/blob/main/prompt.md).

Claude-of-Duty опубликован по лицензии MIT. Точная строка правообладателя из лицензии исходного репозитория:

```text
Copyright (c) 2026 mshumer
```

Этот репозиторий не является буквальным GitHub-форком Claude-of-Duty: игровая кодовая база не включена, а процедура Gauntlet реализована заново.

## Wayfinder и связанные скиллы

Подход к постановке задачи и устранению неизвестности основан на открытом наборе скиллов Мэтта Покока:

- [репозиторий mattpocock/skills](https://github.com/mattpocock/skills);
- [Wayfinder](https://github.com/mattpocock/skills/tree/main/skills/engineering/wayfinder);
- [Grilling](https://github.com/mattpocock/skills/tree/main/skills/productivity/grilling);
- [Domain Modeling](https://github.com/mattpocock/skills/tree/main/skills/engineering/domain-modeling);
- [Research](https://github.com/mattpocock/skills/tree/main/skills/engineering/research);
- [Prototype](https://github.com/mattpocock/skills/tree/main/skills/engineering/prototype);
- [To Spec](https://github.com/mattpocock/skills/tree/main/skills/engineering/to-spec);
- [To Tickets](https://github.com/mattpocock/skills/tree/main/skills/engineering/to-tickets);
- [TDD](https://github.com/mattpocock/skills/tree/main/skills/engineering/tdd);
- [Code Review](https://github.com/mattpocock/skills/tree/main/skills/engineering/code-review).

Репозиторий `mattpocock/skills` опубликован по лицензии MIT:

```text
Copyright (c) 2026 Matt Pocock
```

Мы используем идеи доступной границы решений, исследовательских задач, узких прототипов, точности понятий и превращения решений в проверяемые пакеты. Исходные тексты скиллов не копируются дословно.

## Unlazy

`unlazy-parallel` является модификацией открытого проекта Leonxlnx:

- [репозиторий Leonxlnx/unlazy](https://github.com/Leonxlnx/unlazy);
- исходное ядро редакции `754d9a68109e39b836cc72a39fb9a823f9d6b613`;
- [видео AI LABS о непрерывной параллельной очереди](https://www.youtube.com/watch?v=c47uqR7XB_c).

Исходный проект опубликован по лицензии MIT:

```text
Copyright (c) 2026 Leonxlnx
```

Актуальное ядро upstream уже содержит непрерывное назначение, области,
зависимости, аренды владения, параллельные проверки и повторную проверку
родителем. Наш отдельный слой добавляет нейтральный адаптер Wayfinder 2.0,
обязательные корневые критерии и безопасный `CHECK-ARGV` без оболочки.
Подробности находятся в [NOTICE модификации](skills/unlazy-parallel/NOTICE.md).

## Собственный вклад Wayfinder Gauntlet

Следующие механизмы не заявляются как свойства исходных проектов:

- предварительно подтверждаемый и замораживаемый ключ проверки;
- устойчивые идентификаторы и связь решений с критериями;
- граф работ с исключительным владением файлами, интерфейсами и ресурсами;
- отдельная ветка и рабочее дерево Git для каждого пишущего субагента;
- независимые роли создателя, критика, интегратора и ведущего;
- последовательная интеграция с повторной проверкой собранной системы;
- реестр команд, кодов завершения, SHA и наблюдаемых свидетельств;
- обнаружение устаревших результатов и восстановление прерванного запуска.

Полные условия распространения кода Wayfinder Gauntlet находятся в [LICENSE](LICENSE).
