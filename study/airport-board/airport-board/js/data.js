'use strict';

const STORAGE_KEY = 'airport-board-flights';

const STATUSES = [
  { value: 'cancelled', label: 'Отменен' },
  { value: 'checkin', label: 'Регистрация' },
  { value: 'in-flight', label: 'В полете' },
  { value: 'boarding', label: 'Посадка' },
  { value: 'delayed', label: 'Задерживается' },
  { value: 'arrived', label: 'Прибыл' },
];

const AIRLINES = [
  { value: 'aeroflot', label: 'Аэрофлот' },
  { value: 'rossiya', label: 'Россия' },
  { value: 'ural', label: 'Уральские авиалинии' },
  { value: 's7', label: 'S7 Airlines' },
  { value: 'nordwind', label: 'Nordwind' },
  { value: 'azimuth', label: 'Азимут' },
];

const DIRECTIONS = [
  'Москва SVO', 'Москва DME', 'Сочи', 'Самара', 'Челябинск',
  'Санкт-Петербург', 'Казань', 'Екатеринбург', 'Новосибирск',
];

const TYPES = [
  { value: 'departure', label: 'Вылет' },
  { value: 'arrival', label: 'Прилет' },
];

const SEED = [
  ['2025-04-27', '08:55', 'Москва SVO', 'SU-1651', 'aeroflot', 'arrived', 'arrival'],
  ['2025-04-27', '09:20', 'Сочи', 'FV-6502', 'rossiya', 'arrived', 'arrival'],
  ['2025-04-27', '09:40', 'Москва SVO', 'SU-1637', 'aeroflot', 'arrived', 'arrival'],
  ['2025-04-27', '09:50', 'Москва DME', 'U6-526', 'ural', 'boarding', 'arrival'],
  ['2025-04-27', '10:20', 'Самара', 'U6-484', 's7', 'boarding', 'arrival'],
  ['2025-04-27', '10:50', 'Москва SVO', 'SU-1645', 'aeroflot', 'boarding', 'arrival'],
  ['2025-04-27', '11:15', 'Челябинск', 'U6-482', 'rossiya', 'cancelled', 'arrival'],
  ['2025-04-27', '11:40', 'Санкт-Петербург', 'FV-6892', 'nordwind', 'in-flight', 'arrival'],
  ['2025-04-27', '12:05', 'Москва SVO', 'N4-124', 's7', 'in-flight', 'arrival'],
  ['2025-04-27', '12:15', 'Казань', 'U6-615', 'ural', 'delayed', 'arrival'],
  ['2025-04-27', '12:20', 'Москва DME', 'U6-44', 'ural', 'checkin', 'arrival'],
  ['2025-04-27', '12:30', 'Москва DME', 'U6-34', 'ural', 'checkin', 'arrival'],
  ['2025-04-27', '12:45', 'Москва DME', 'S7-2008', 'azimuth', 'delayed', 'arrival'],
  ['2025-04-27', '12:50', 'Москва SVO', 'SU-1621', 'aeroflot', 'cancelled', 'arrival'],
  ['2025-04-27', '07:30', 'Москва SVO', 'SU-1650', 'aeroflot', 'in-flight', 'departure'],
  ['2025-04-27', '08:10', 'Сочи', 'FV-6501', 'rossiya', 'in-flight', 'departure'],
  ['2025-04-27', '09:05', 'Екатеринбург', 'U6-261', 'ural', 'boarding', 'departure'],
  ['2025-04-27', '10:00', 'Новосибирск', 'S7-5302', 's7', 'checkin', 'departure'],
  ['2025-04-27', '10:35', 'Санкт-Петербург', 'FV-6893', 'nordwind', 'delayed', 'departure'],
  ['2025-04-27', '11:20', 'Казань', 'U6-616', 'ural', 'checkin', 'departure'],
  ['2025-04-27', '12:40', 'Москва DME', 'S7-2009', 'azimuth', 'cancelled', 'departure'],
].map(([date, time, direction, flight, airline, status, type], i) => ({
  id: i + 1, date, time, direction, flight, airline, status, type,
}));

function getFlights() {
  const raw = localStorage.getItem(STORAGE_KEY);
  if (!raw) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(SEED));
    return SEED.map((f) => ({ ...f }));
  }
  try {
    return JSON.parse(raw);
  } catch (e) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(SEED));
    return SEED.map((f) => ({ ...f }));
  }
}

function saveFlights(array) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(array));
}

const labelOf = (list, value) => (list.find((i) => i.value === value) || {}).label || value;

function formatDate(iso) {
  const months = ['янв.', 'февр.', 'мар.', 'апр.', 'мая', 'июн.', 'июл.', 'авг.', 'сент.', 'окт.', 'нояб.', 'дек.'];
  const [, m, d] = iso.split('-').map(Number);
  return `${d} ${months[m - 1]}`;
}

function sortByTime(array) {
  return [...array].sort((a, b) => `${a.date} ${a.time}`.localeCompare(`${b.date} ${b.time}`));
}
