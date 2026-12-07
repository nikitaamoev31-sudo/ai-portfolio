'use strict';

/* Общая логика табло: вкладки, поиск, отрисовка таблицы.
   Используется и на странице пользователя, и в админке. */

const board = {
  flights: [],
  type: 'departure',
  query: '',
  editing: false,
  tbody: null,
};

function airlineLogo(value) {
  const label = labelOf(AIRLINES, value);
  const img = document.createElement('img');
  img.className = 'airline-logo';
  img.src = `img/airlines/${value}.png`;
  img.alt = label;
  img.width = 70;
  img.height = 22;
  // Если файла логотипа нет — показываем название текстом
  img.addEventListener('error', () => {
    const span = document.createElement('span');
    span.className = `airline airline--${value}`;
    span.textContent = label;
    img.replaceWith(span);
  });
  return img;
}

function createStatusSelect(obj) {
  const select = document.createElement('select');
  select.className = `status-select status-select--${obj.status}`;
  select.setAttribute('aria-label', `Статус рейса ${obj.flight}`);
  STATUSES.forEach(({ value, label }) => {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = label;
    option.selected = value === obj.status;
    select.append(option);
  });
  select.addEventListener('change', () => {
    obj.status = select.value;
    select.className = `status-select status-select--${obj.status}`;
  });
  return select;
}

function createCell(className, label, content) {
  const td = document.createElement('td');
  td.className = `board__cell board__cell--${className}`;
  td.dataset.label = label;
  if (content instanceof Node) td.append(content);
  else td.textContent = content;
  return td;
}

function createTableTr(obj) {
  const tr = document.createElement('tr');
  tr.className = 'board__row';
  tr.dataset.id = obj.id;

  tr.append(
    createCell('date', 'Дата', formatDate(obj.date)),
    createCell('time', 'Время', obj.time),
    createCell('direction', 'Направление', obj.direction),
    createCell('flight', 'Рейс', obj.flight),
    createCell('airline', 'Авиакомпания', airlineLogo(obj.airline)),
  );

  if (board.editing) {
    tr.append(createCell('status', 'Статус', createStatusSelect(obj)));
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'board__delete';
    del.setAttribute('aria-label', `Удалить рейс ${obj.flight}`);
    del.addEventListener('click', () => {
      board.flights = board.flights.filter((f) => f.id !== obj.id);
      tr.remove();
    });
    tr.append(createCell('delete', '', del));
  } else {
    const status = document.createElement('span');
    status.className = `status status--${obj.status}`;
    status.textContent = labelOf(STATUSES, obj.status);
    tr.append(createCell('status', 'Статус', status));
  }
  return tr;
}

function render(array) {
  board.tbody.innerHTML = '';
  const query = board.query.trim().toLowerCase();
  const visible = sortByTime(array)
    .filter((f) => f.type === board.type)
    .filter((f) => f.direction.toLowerCase().includes(query));

  if (!visible.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.className = 'board__empty';
    td.colSpan = 7;
    td.textContent = 'Рейсы не найдены';
    tr.append(td);
    board.tbody.append(tr);
    return;
  }
  visible.forEach((obj) => board.tbody.append(createTableTr(obj)));
}

function initBoard() {
  board.tbody = document.querySelector('.board__body');
  board.flights = getFlights();

  const tabs = document.querySelectorAll('.tabs__btn');
  tabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      tabs.forEach((t) => {
        t.classList.toggle('tabs__btn--active', t === tab);
        t.setAttribute('aria-pressed', String(t === tab));
      });
      board.type = tab.dataset.type;
      render(board.flights);
    });
  });

  const search = document.querySelector('.search__input');
  search.addEventListener('keyup', () => {
    board.query = search.value;
    render(board.flights);
  });

  render(board.flights);
}
