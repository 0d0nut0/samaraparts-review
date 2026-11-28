// Сборка CSS (Dockerfile, этап css): настройки темы — те же, что у Tailwind в браузере в режиме разработки
const config = require('./app/templates/_tailwind_config.json');

module.exports = {
  ...config,
  // Классы ищутся в шаблонах, Python-коде (бейджи статусов и т. п.) и скриптах
  content: ['./app/templates/**/*.html', './app/**/*.py', './app/static/*.js'],
};
