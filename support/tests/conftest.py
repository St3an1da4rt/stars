import os

# Тесты не должны писать в рабочий файл магазина (data/shop_state.json):
# пустой путь = данные только в памяти. Ставится до импорта app.*.
os.environ["SHOP_STATE_PATH"] = ""
