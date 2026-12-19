"""My Agentic: Malay for the Inbox, SMTP sending and the WhatsApp page."""

MS_MINE: dict[str, str] = {
    "Open an email first.": "Buka e-mel dahulu.",
    "Write something first.": "Tulis sesuatu dahulu.",
    "Say what the email is about.": "Nyatakan tentang apa e-mel itu.",
    "Type a question.": "Taip soalan.",
    "The AI is not answering right now: {why}": "AI tidak menjawab sekarang: {why}",
    "Remove a Microsoft account from its own menu.": "Buang akaun Microsoft daripada menunya sendiri.",
    "Connecting Outlook needs the owner's account.": "Menyambung Outlook memerlukan akaun pemilik.",
    "Connect WhatsApp first (Settings > Channels > WhatsApp, scan the QR code).": (
        "Sambungkan WhatsApp dahulu (Tetapan > Saluran > WhatsApp, imbas kod QR)."
    ),
    "That chat was not found.": "Sembang itu tidak dijumpai.",
    "WhatsApp did not answer: {why}": "WhatsApp tidak menjawab: {why}",
    "That email account is not connected here.": "Akaun e-mel itu tidak disambungkan di sini.",
    "Your Microsoft connection may not do this. Reconnect the account once.": (
        "Sambungan Microsoft anda tidak boleh melakukan ini. Sambungkan semula akaun itu sekali."
    ),
    "Microsoft said: {why}": "Microsoft berkata: {why}",
    "That was not found in Gmail.": "Itu tidak dijumpai dalam Gmail.",
    "Gmail said: {why}": "Gmail berkata: {why}",
    "The mail server did not answer.": "Pelayan mel tidak menjawab.",
    "That message was not found.": "Mesej itu tidak dijumpai.",
    "This mailbox has no Trash folder.": "Peti mel ini tiada folder Sampah.",
    "That attachment was not found.": "Lampiran itu tidak dijumpai.",
    "Add at least one recipient.": "Tambah sekurang-kurangnya seorang penerima.",
    "Sending is not set up for this account. Add its SMTP server first.": (
        "Penghantaran belum disediakan untuk akaun ini. Tambah pelayan SMTP-nya dahulu."
    ),
    "This mailbox has no {folder} folder.": "Peti mel ini tiada folder {folder}.",
    "The mail server did not list the messages.": "Pelayan mel tidak menyenaraikan mesej.",
    "The mail server refused the change.": "Pelayan mel menolak perubahan itu.",
    "Could not save the message in {name}.": "Tidak dapat menyimpan mesej dalam {name}.",
    "Could not move the message.": "Tidak dapat memindahkan mesej.",
    "Could not reach {host} on port {port} to send.": (
        "Tidak dapat mencapai {host} pada port {port} untuk menghantar."
    ),
    "The mail server refused the sign-in for sending. Check the app password.": (
        "Pelayan mel menolak log masuk untuk menghantar. Semak kata laluan aplikasi."
    ),
    "The mail server did not take the message: {why}": "Pelayan mel tidak menerima mesej: {why}",
    "Use an SMTP port: 465 (SSL) or 587 (STARTTLS).": "Gunakan port SMTP: 465 (SSL) atau 587 (STARTTLS).",
    "List my email accounts": "Senaraikan akaun e-mel saya",
    "Check the inbox": "Semak peti masuk",
    "Search email": "Cari e-mel",
    "Read an email": "Baca e-mel",
    "Draft an email": "Draf e-mel",
    "Send an email": "Hantar e-mel",
    # Several email accounts: naming them, the default sender, setup (wt/mail).
    "Name an email account": "Namakan akaun e-mel",
    "No email account is connected yet. Connect one on the Inbox page.": (
        "Belum ada akaun e-mel disambungkan. Sambungkan satu di halaman Peti Masuk."
    ),
    "More than one account matches {name}: {list}. Say which one (its address or name).": (
        "Lebih daripada satu akaun sepadan dengan {name}: {list}. Nyatakan yang mana (alamat "
        "atau namanya)."
    ),
    "No connected account matches {name}. Connected: {list}.": (
        "Tiada akaun disambungkan yang sepadan dengan {name}. Disambungkan: {list}."
    ),
    (
        "Microsoft did not accept this account. For a personal Outlook.com or Hotmail "
        "account, the Microsoft app must allow personal accounts: in Microsoft Entra, open the "
        "app > Authentication > Supported account types and choose any organization and "
        "personal Microsoft accounts (Settings > Email accounts shows the steps). Or add it by "
        "IMAP instead."
    ): (
        "Microsoft tidak menerima akaun ini. Untuk akaun peribadi Outlook.com atau Hotmail, "
        "aplikasi Microsoft mesti membenarkan akaun peribadi: dalam Microsoft Entra, buka "
        "aplikasi > Authentication > Supported account types dan pilih mana-mana organisasi "
        "dan akaun Microsoft peribadi (Tetapan > Akaun e-mel menunjukkan langkahnya). Atau "
        "tambahkannya melalui IMAP."
    ),
    "I could not attach {name} here. It is in your files in the app.": (
        "Saya tidak dapat melampirkan {name} di sini. Ia ada dalam fail anda di aplikasi."
    ),
    "Deep research on the web": "Penyelidikan mendalam di web",
    "Standard document layout": "Susun atur dokumen standard",
    "Copy a file with changes": "Salin fail dengan perubahan",
    "Remember a file's format": "Ingat format fail",
    "Work on it in the background": "Buat di latar belakang",
    "Check if a text is AI-written": "Semak sama ada teks ditulis oleh AI",
    "Edit writing to sound natural": "Sunting tulisan supaya kedengaran semula jadi",
    "Analyse a social-media post": "Analisis hantaran media sosial",
    "Check Claude Code on my laptop": "Semak Claude Code di laptop saya",
    "Ask Claude Code on my laptop": "Tanya Claude Code di laptop saya",
    "Get a Claude Code answer": "Dapatkan jawapan Claude Code",
    "That token is not valid (or revoked).": "Token itu tidak sah (atau telah dibatalkan).",
    "That token was not found.": "Token itu tidak dijumpai.",
    "Only a job still waiting can be cancelled.": (
        "Hanya kerja yang masih menunggu boleh dibatalkan."
    ),
    "That job was not found.": "Kerja itu tidak dijumpai.",
    "Social-media topic report": "Laporan topik media sosial",
    "Social report status": "Status laporan sosial",
    "Grey Pulse topics": "Topik Grey Pulse",
    "{name}, you have reached today's limit for the assistant. Try again tomorrow.": (
        "{name}, anda telah mencapai had hari ini untuk pembantu. Cuba lagi esok."
    ),
    "Type the number with its country code.": "Taip nombor dengan kod negaranya.",
    "That number has access already.": "Nombor itu sudah ada akses.",
    "That person has no access here.": "Orang itu tiada akses di sini.",
    # Tender tools and skill zips
    "Analyse a tender document": "Analisis dokumen tender",
    "Tender costing sheet": "Kertas kos tender",
    "Find tender suppliers": "Cari pembekal tender",
    "Draft supplier RFQs": "Draf RFQ kepada pembekal",
    "Tender desk": "Meja tender",
    "Check a file is anonymous": "Semak fail tanpa nama",
    "Run a skill's page script": "Jalankan skrip halaman kemahiran",
    "Work on ePerolehan (read and move)": "Kerja di ePerolehan (baca dan bergerak)",
    "Change an ePerolehan draft": "Ubah draf ePerolehan",
    "Only the owner can bring in a skill zip.": "Hanya pemilik boleh membawa masuk zip kemahiran.",
    "That file could not be read.": "Fail itu tidak dapat dibaca.",
}
