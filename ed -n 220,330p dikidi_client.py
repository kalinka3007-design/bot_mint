[1mdiff --git a/dikidi_client.py b/dikidi_client.py[m
[1mindex db043ee..2480b63 100644[m
[1m--- a/dikidi_client.py[m
[1m+++ b/dikidi_client.py[m
[36m@@ -245,6 +245,54 @@[m [mclass DikidiClient:[m
         _cache_put(key, result)[m
         return result[m
 [m
[32m+[m[32m    async def create_booking([m
[32m+[m[32m        self,[m
[32m+[m[32m        master_id: str,[m
[32m+[m[32m        service_ids: list[str],[m
[32m+[m[32m        date_str: str,        # "2026-11-29"[m
[32m+[m[32m        time_str: str,        # "14:30"[m
[32m+[m[32m        client_name: str,[m
[32m+[m[32m        client_phone: str,[m
[32m+[m[32m    ) -> dict[str, Any]:[m
[32m+[m[32m        """[m
[32m+[m[32m        Создаёт запись в DiKidi.[m
[32m+[m
[32m+[m[32m        ⚠️ Эндпоинт и формат payload нужно проверить через DevTools браузера.[m
[32m+[m[32m        См. инструкцию после запуска скрипта.[m
[32m+[m[32m        """[m
[32m+[m[32m        sids = [str(s) for s in service_ids][m
[32m+[m[32m        params: list[tuple[str, str]] = [[m
[32m+[m[32m            ("company_id", self.company_id),[m
[32m+[m[32m            ("master_id", master_id),[m
[32m+[m[32m            ("date", date_str),[m
[32m+[m[32m            ("time", time_str),[m
[32m+[m[32m            ("client_name", client_name),[m
[32m+[m[32m            ("client_phone", client_phone),[m
[32m+[m[32m        ][m
[32m+[m[32m        for sid in sids:[m
[32m+[m[32m            params.append(("services_id[]", sid))[m
[32m+[m
[32m+[m[32m        url = f"{BASE_URL}/ru/ajax/newrecord/to_record/?{urlencode(params)}"[m
[32m+[m
[32m+[m[32m        try:[m
[32m+[m[32m            client = await self._get_client()[m
[32m+[m[32m            r = await client.post(url, headers={[m
[32m+[m[32m                "X-Requested-With": "XMLHttpRequest",[m
[32m+[m[32m                "Referer": f"{BASE_URL}/ru/record/{self.company_id}",[m
[32m+[m[32m            })[m
[32m+[m[32m            r.raise_for_status()[m
[32m+[m[32m            data = r.json()[m
[32m+[m[32m        except (httpx.HTTPError, ValueError) as e:[m
[32m+[m[32m            raise DikidiError(f"Ошибка создания записи: {e}") from e[m
[32m+[m
[32m+[m[32m        if not isinstance(data, dict):[m
[32m+[m[32m            raise DikidiError("DiKidi вернул неожиданный ответ при создании записи")[m
[32m+[m
[32m+[m[32m        if data.get("error") or data.get("status") == "error":[m
[32m+[m[32m            raise DikidiError(f"DiKidi отклонил запись: {data}")[m
[32m+[m
[32m+[m[32m        return data[m
[32m+[m
     async def healthcheck(self) -> bool:[m
         """Проверка доступности DiKidi API. Учитывает кэш masters (30 мин)."""[m
         try:[m
