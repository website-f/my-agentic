"""My Agentic: Malay for the WhatsApp page's media and the session watchdog (19 Dec 2026)."""

MS_WA_PAGE: dict[str, str] = {
    # api/routers/wa_chats.py
    "That file is too large to send on WhatsApp (up to {mb} MB).": (
        "Fail itu terlalu besar untuk dihantar di WhatsApp (sehingga {mb} MB)."
    ),
    "WhatsApp no longer has this file (it may have expired on the phone).": (
        "WhatsApp tidak lagi menyimpan fail ini (mungkin telah luput di telefon)."
    ),
    # channels/wa_watch.py
    "WhatsApp keeps failing to connect": "WhatsApp asyik gagal bersambung",
    "The session is {status} and {n} restarts in the last 30 minutes did not bring it back. "
    "{hint}": (
        "Sesi berstatus {status} dan {n} kali mula semula dalam 30 minit lepas tidak "
        "memulihkannya. {hint}"
    ),
    "The WhatsApp gateway ({version}) is out of date: WhatsApp refuses old versions. Update "
    "WAHA (pull the newest devlikeapro/waha image and restart it); the phone stays logged in.": (
        "Get laluan WhatsApp ({version}) sudah lapuk: WhatsApp menolak versi lama. Kemas kini "
        "WAHA (tarik imej devlikeapro/waha terbaharu dan mulakan semula); telefon kekal log masuk."
    ),
    "The WhatsApp gateway may be out of date (update WAHA: pull the newest devlikeapro/waha "
    "image and restart it). If WhatsApp logged the phone out, press Reconnect on the WhatsApp "
    "page and scan the new QR code.": (
        "Get laluan WhatsApp mungkin sudah lapuk (kemas kini WAHA: tarik imej devlikeapro/waha "
        "terbaharu dan mulakan semula). Jika WhatsApp telah mengeluarkan telefon, tekan Sambung "
        "semula di halaman WhatsApp dan imbas kod QR yang baharu."
    ),
    "The WhatsApp gateway is not answering": "Get laluan WhatsApp tidak menjawab",
    "WAHA has not answered for 15 minutes, so WhatsApp messages are not coming in. Check that "
    "the WAHA container is running.": (
        "WAHA tidak menjawab selama 15 minit, jadi mesej WhatsApp tidak masuk. Pastikan bekas "
        "WAHA sedang berjalan."
    ),
}
