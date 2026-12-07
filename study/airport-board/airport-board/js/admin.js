'use strict';

function fillSelect(select, items) {
  items.forEach((item) => {
    const option = document.createElement('option');
    option.value = typeof item === 'string' ? item : item.value;
    option.textContent = typeof item === 'string' ? item : item.label;
    select.append(option);
  });
}

const RULES = {
  date: (v) => /^\d{4}-\d{2}-\d{2}$/.test(v) || 'Укажите дату',
  time: (v) => /^([01]\d|2[0-3]):[0-5]\d$/.test(v) || 'Укажите время',
  direction: (v) => v !== '' || 'Выберите направление',
  flight: (v) => /^[A-ZА-Я0-9]{2}-\d{1,4}$/i.test(v) || 'Формат: SU-1234',
  airline: (v) => v !== '' || 'Выберите авиакомпанию',
  status: (v) => v !== '' || 'Выберите статус',
  type: (v) => v !== '' || 'Выберите тип',
};

function validate(form) {
  let ok = true;
  Object.keys(RULES).forEach((name) => {
    const field = form.elements[name];
    const value = field.value.trim();
    const result = RULES[name](value);
    const error = form.querySelector(`[data-error-for="${name}"]`);
    const valid = result === true;
    field.classList.toggle('field__control--invalid', !valid);
    field.setAttribute('aria-invalid', String(!valid));
    if (error) error.textContent = valid ? '' : result;
    if (!valid) ok = false;
  });
  return ok;
}

function initAdmin() {
  const form = document.querySelector('.add-form');
  fillSelect(form.elements.direction, DIRECTIONS);
  fillSelect(form.elements.airline, AIRLINES);
  fillSelect(form.elements.status, STATUSES);
  fillSelect(form.elements.type, TYPES);

  // В макете у полей даты и времени текстовые плейсхолдеры:
  // показываем их, а нативный выбор включаем при фокусе.
  ['date', 'time'].forEach((name) => {
    const field = form.elements[name];
    field.addEventListener('focus', () => { field.type = name; });
    field.addEventListener('blur', () => { if (!field.value) field.type = 'text'; });
  });
  form.addEventListener('reset', () => {
    form.elements.date.type = 'text';
    form.elements.time.type = 'text';
  });

  initBoard();

  const editBtn = document.querySelector('.header__edit');
  const saveBtn = document.querySelector('.header__save');

  function setEditing(on) {
    board.editing = on;
    editBtn.textContent = on ? 'отменить редактирование' : 'редактирование';
    editBtn.setAttribute('aria-pressed', String(on));
    document.body.classList.toggle('is-editing', on);
  }

  editBtn.addEventListener('click', () => {
    if (board.editing) {
      // Отмена: ничего не сохраняем, берём старые данные из localStorage
      board.flights = getFlights();
      setEditing(false);
    } else {
      setEditing(true);
    }
    render(board.flights);
  });

  saveBtn.addEventListener('click', () => {
    saveFlights(board.flights);
    setEditing(false);
    board.flights = getFlights();
    render(board.flights);
  });

  form.addEventListener('input', (e) => {
    if (e.target.classList.contains('field__control--invalid')) validate(form);
  });

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    if (!validate(form)) return;

    const stored = getFlights();
    const obj = {
      id: Math.max(0, ...stored.map((f) => f.id), ...board.flights.map((f) => f.id)) + 1,
      date: form.elements.date.value,
      time: form.elements.time.value,
      direction: form.elements.direction.value,
      flight: form.elements.flight.value.trim().toUpperCase(),
      airline: form.elements.airline.value,
      status: form.elements.status.value,
      type: form.elements.type.value,
    };

    stored.push(obj);
    saveFlights(stored);
    board.flights.push({ ...obj });

    if (obj.type === board.type && obj.direction.toLowerCase().includes(board.query.trim().toLowerCase())) {
      render(board.flights);
    }
    form.reset();
  });
}

document.addEventListener('DOMContentLoaded', initAdmin);
