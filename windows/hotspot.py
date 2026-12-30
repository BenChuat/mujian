"""Hold a Windows Wi-Fi Direct legacy access point until the room host closes stdin."""
import asyncio
from contextlib import suppress
import json
import secrets
import sys
import threading


def reply(**fields):
    # A single JSON line can also be read through Windows' redirected console handles.
    print(json.dumps(fields, ensure_ascii=True), flush=True)


async def advertise():
    from winrt.windows.devices.wifidirect import (
        WiFiDirectAdvertisementPublisher, WiFiDirectAdvertisementPublisherStatus as Status,
        WiFiDirectConnectionListener, WiFiDirectConnectionStatus, WiFiDirectDevice, WiFiDirectError,
    )
    from winrt.windows.security.credentials import PasswordCredential

    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    publisher = WiFiDirectAdvertisementPublisher()
    advertisement = publisher.advertisement
    advertisement.is_autonomous_group_owner_enabled = True
    settings = advertisement.legacy_settings
    settings.is_enabled = True
    ssid = "Mujian-" + secrets.token_hex(3).upper()
    password = secrets.token_hex(8)
    credential = PasswordCredential()
    credential.password = password
    settings.ssid = ssid
    settings.passphrase = credential

    events = asyncio.Queue()
    clients = {}
    connecting = set()

    def publication_changed(sender, args):
        loop.call_soon_threadsafe(events.put_nowait, (args.status, args.error))

    def retire(device_id, device):
        current = clients.get(device_id)
        if not current or current[0] is not device:
            return
        del clients[device_id]
        with suppress(OSError):
            device.remove_connection_status_changed(current[1])
        with suppress(OSError):
            device.close()

    async def accept(request):
        try:
            device_id = request.device_information.id
            device = await asyncio.wait_for(WiFiDirectDevice.from_id_async(device_id), 15)
            if device is None:
                return
            def changed(sender, _):
                if sender.connection_status == WiFiDirectConnectionStatus.DISCONNECTED:
                    loop.call_soon_threadsafe(retire, device_id, device)
            previous = clients.get(device_id)
            if previous is not None:
                retire(device_id, previous[0])
            token = device.add_connection_status_changed(changed)
            clients[device_id] = device, token
        except (OSError, TimeoutError):
            pass  # The client can retry a WLAN association without restarting the AP.
        finally:
            request.close()

    def schedule(request):
        if len(connecting) >= 8:
            request.close()
            return
        task = loop.create_task(accept(request))
        connecting.add(task)
        task.add_done_callback(connecting.discard)

    def connection_requested(sender, args):
        request = args.get_connection_request()
        loop.call_soon_threadsafe(schedule, request)

    def watch_owner():
        try:
            sys.stdin.buffer.read()
        finally:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(stopped.set)

    threading.Thread(target=watch_owner, daemon=True).start()
    publication_token = publisher.add_status_changed(publication_changed)
    listener = connection_token = None
    finished = None
    try:
        publisher.start()
        async with asyncio.timeout(12):
            while True:
                status, error = await events.get()
                if status == Status.STARTED:
                    break
                if status in (Status.ABORTED, Status.STOPPED):
                    if error == WiFiDirectError.RADIO_NOT_AVAILABLE:
                        raise RuntimeError("请打开电脑 Wi-Fi，或改用手机热点。")
                    if error == WiFiDirectError.RESOURCE_IN_USE:
                        raise RuntimeError("无线网卡正被占用。请关闭现有移动热点，或直接使用它。")
                    raise RuntimeError("这台电脑无法提供放映热点，请使用已有 Wi-Fi 或手机热点。")
        # Microsoft starts listening after the publisher reports Started. Legacy
        # stations still need FromIdAsync acceptance, with the device kept alive.
        listener = WiFiDirectConnectionListener()
        connection_token = listener.add_connection_requested(connection_requested)
        reply(ok=True, ssid=ssid, password=password)
        finished = loop.create_task(stopped.wait())
        while not stopped.is_set():
            event = loop.create_task(events.get())
            done, _ = await asyncio.wait([event, finished], return_when=asyncio.FIRST_COMPLETED)
            if event not in done:
                event.cancel()
                break
            if event.result()[0] in (Status.ABORTED, Status.STOPPED):
                break
    finally:
        if finished:
            finished.cancel()
        if connection_token is not None:
            with suppress(OSError):
                listener.remove_connection_requested(connection_token)
        with suppress(OSError):
            publisher.remove_status_changed(publication_token)
            publisher.stop()
        for task in list(connecting):
            task.cancel()
        if connecting:
            await asyncio.gather(*connecting, return_exceptions=True)
        for device_id, (device, _) in list(clients.items()):
            retire(device_id, device)


def main():
    try:
        from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
        init_apartment(ApartmentType.MULTI_THREADED)
        try:
            asyncio.run(advertise())
        finally:
            uninit_apartment()
    except RuntimeError as exc:
        reply(ok=False,error=str(exc))
    except (OSError, ImportError, TimeoutError) as exc:
        code = getattr(exc, "winerror", None)
        detail = f"（系统代码 {code}）" if code is not None else ""
        reply(ok=False, error=f"这台电脑未能建立放映热点{detail}。请使用已有 Wi-Fi，或让电脑加入手机热点。")


if __name__ == "__main__":
    main()
