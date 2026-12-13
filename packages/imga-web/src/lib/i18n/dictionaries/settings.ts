import type { Bundle } from "./types";

/** settings alan sözlüğü (Sprint 12 i18n). */
export const settings: Bundle = {
  tr: {
    // --- ortak (settings alanı içi) ---
    "settings.common.saving": "Kaydediliyor…",
    "settings.common.delete": "Sil",
    "settings.common.edit": "Düzenle",
    "settings.common.add": "Ekle",
    "settings.common.disabled": "Devre dışı",
    "settings.common.optional": "(opsiyonel)",
    "settings.common.reorderFailed": "Sıralama kaydedilemedi.",
    "settings.common.dragHandle": "Sıralama tutamağı",
    "settings.common.actionFailed": "İşlem başarısız.",
    "settings.common.updateFailed": "Güncelleme başarısız.",
    "settings.common.formInvalid": "Form geçersiz.",
    "settings.common.dismiss": "Vazgeç",

    // --- index ---
    "settings.index.title": "Ayarlar",
    "settings.index.subtitle":
      "Kurum yapılandırması — otomasyon politikası, kategori taksonomisi.",
    "settings.index.loadError": "Ayarlar yüklenemedi.",
    "settings.index.profile.title": "Şirket Profili",
    "settings.index.profile.desc":
      "Sektör, büyüklük ve iş tanımı — strateji raporları için bağlam.",
    "settings.index.integrations.title": "Yapay Zekâ Modeli",
    "settings.index.integrations.desc":
      "Kurumunuz için tanımlı model ve API anahtarları — IMGA tarafından yönetilir.",
    "settings.index.prompts.title": "Yapay Zeka Prompt'ları",
    "settings.index.prompts.desc":
      "SWOT, OKR, Yönetici Özeti ve yorum sınıflandırma prompt'larını düzenleyin — deploy gerekmez.",
    "settings.index.taxonomies.title": "Şikayet Kategorileri",
    "settings.index.taxonomies.desc":
      "Şirket-perspektifi taksonomisi — etiket, anahtar kelime, sıralama.",
    "settings.index.sla.title": "SLA Kuralları",
    "settings.index.sla.desc":
      "Yanıt/çözüm sürelerini koşullara göre yönet (uyarı şu an aktif).",
    "settings.index.kpi.title": "KPI Hedefleri",
    "settings.index.kpi.desc":
      "NPS / hacim / manuel inceleme oranı için dönemsel hedef koy; dashboard kartları başarımı bu sayıyla ölçer.",
    "settings.index.engagement.title": "Katılım Oranı",
    "settings.index.engagement.desc":
      "Aylık işlem adedinizi girin; sistem yorum/işlem oranını hesaplayıp değerlendirir.",
    "settings.index.dimensions.title": "İş Boyutları",
    "settings.index.dimensions.desc":
      "Segment / ürün hattı / kanal / müşteri tier'ı — CSV upload eşleştirmesi + dashboard kırılımı.",
    "settings.index.users.title": "Kullanıcılar",
    "settings.index.users.desc":
      "Kurum üyeleri + davet gönderme / iptal etme.",
    "settings.index.briefings.title": "Zamanlanmış Brifingler",
    "settings.index.briefings.desc":
      'Haftalık / aylık otomatik yönetici brifingi; alıcı listesi + manuel "Şimdi gönder" testi.',

    // --- profile ---
    "settings.profile.title": "Şirket Profili",
    "settings.profile.subtitle":
      "Bu bilgiler stratejik raporlarda (SWOT, OKR) prompta verilir; sektöre ve büyüklüğe göre özelleştirilmiş analiz üretilir.",
    "settings.profile.loadError": "Profil yüklenemedi.",
    "settings.profile.industry": "Sektör",
    "settings.profile.industryPlaceholder": "Sektör seçin",
    "settings.profile.industryOther": "Sektör (serbest metin)",
    "settings.profile.industryOtherPlaceholder": "Örn. Kuyumculuk",
    "settings.profile.requiredSuffix": " — bu alan zorunlu",
    "settings.profile.companySize": "Şirket büyüklüğü",
    "settings.profile.companySizePlaceholder": "Büyüklük seçin",
    "settings.profile.businessDescription": "İş tanımı",
    "settings.profile.businessDescriptionPlaceholder":
      "Hangi ürün/hizmeti veriyorsunuz, kimi hedefliyorsunuz?",
    "settings.profile.saved": "Profil kaydedildi.",
    "settings.profile.invalidField": "Geçersiz alan: {detail}",
    "settings.profile.saveFailed": "Kayıt başarısız.",

    // --- terim sözlüğü (profile + tenant-create sihirbazı paylaşır) ---
    "settings.terminology.label": "Terim sözlüğü",
    "settings.terminology.help":
      "Kurumunuza özel terimler (ürün adı, iç jargon vb.) — sınıflandırma ve rapor metinlerinde eş anlamlıyla değiştirilmeden birebir korunur.",
    "settings.terminology.termPlaceholder": "Terim",
    "settings.terminology.notePlaceholder": "Not (opsiyonel)",
    "settings.terminology.termLabel": "Terim",
    "settings.terminology.noteLabel": "Not",
    "settings.terminology.removeAria": "Terimi sil",
    "settings.terminology.add": "Terim ekle",
    "settings.terminology.count": "{n} / {max} terim",
    "settings.terminology.aiNote": "Bu terimler yapay zekâ çıktılarında birebir korunur.",

    // --- integrations (yapay zekâ bağlantısı — 2026-08-09'dan beri
    // salt okunur; yönetim IMGA/süper-yönetici tarafında) ---
    "settings.integrations.title": "Yapay Zekâ Modeli",
    "settings.integrations.subtitle":
      "Kurumunuz için tanımlı yapay zekâ sağlayıcısı ve modeli. Anahtarın tamamı asla ekranda gösterilmez — yalnızca son 4 karakter önizlemesi.",
    "settings.integrations.managedTitle": "IMGA tarafından yönetilir",
    "settings.integrations.managedDesc":
      "Yapay zekâ modeli ve API anahtarları IMGA tarafından yönetilir. Değişiklik gerekiyorsa IMGA ekibiyle iletişime geçin.",
    "settings.integrations.loadError": "Yapılandırma yüklenemedi.",
    "settings.integrations.empty":
      "Bu kurum için henüz yapay zekâ bağlantısı tanımlanmamış. IMGA ekibi tanımladığında burada görünür.",
    "settings.integrations.primary": "Birincil",
    "settings.integrations.backup": "Yedek {n}",
    "settings.integrations.statusActive": "Aktif",
    "settings.integrations.statusInactive": "Devre dışı",
    "settings.integrations.lastFailed": "Son başarısız: {date}",
    "settings.integrations.warning": "dikkat",
    "settings.integrations.modelField": "Model",
    "settings.integrations.modelDefault": "Varsayılan model",

    // --- engagement (katılım oranı) ---
    "settings.engagement.title": "Katılım Oranı",
    "settings.engagement.subtitle":
      "Aylık işlem adedinizi girin; sistem o ayın yorum sayısını sayıp katılım oranını (yorum / işlem) hesaplar.",
    "settings.engagement.loadError": "Katılım tablosu alınamadı.",
    "settings.engagement.noData": "Girilmedi",
    "settings.engagement.deleteConfirm":
      "Bu ayın işlem adedi kaydını silmek istediğinizden emin misiniz?",
    "settings.engagement.deleted": "Kayıt silindi.",
    "settings.engagement.saved": "İşlem adedi kaydedildi.",
    "settings.engagement.countMustBeInteger": "İşlem adedi 0 veya daha büyük bir tam sayı olmalı.",
    "settings.engagement.col.month": "Ay",
    "settings.engagement.col.transactions": "İşlem adedi",
    "settings.engagement.col.reviews": "Yorum sayısı",
    "settings.engagement.col.pct": "Katılım %",
    "settings.engagement.col.rating": "Değerlendirme",
    "settings.engagement.col.actions": "İşlem",
    "settings.engagement.form.title": "Aylık işlem adedi",
    "settings.engagement.form.help": "Aynı ay yeniden girilirse önceki değer güncellenir.",
    "settings.engagement.form.month": "Ay",
    "settings.engagement.form.transactions": "İşlem adedi",
    "settings.engagement.form.notes": "Not (opsiyonel)",
    "settings.engagement.form.notesPlaceholder": "Kaynak, revizyon nedeni…",
    "settings.engagement.form.submit": "Kaydet",
    "settings.engagement.bands.title": "Değerlendirme bantları",
    "settings.engagement.bands.managedByImga":
      "Bantlar sektörünüze göre IMGA tarafından belirlenir.",
    "settings.engagement.csv.download": "CSV indir",
    "settings.engagement.csv.header": "Ay;İşlem adedi;Yorum sayısı;Katılım %;Değerlendirme",

    // --- kpi-goals ---
    "settings.kpi.title": "KPI Hedefleri",
    "settings.kpi.subtitle":
      "Kuruma metrik bazlı dönem hedefi koyun. Dashboard kartlarında ve executive briefing'lerde achievement yüzdesi olarak görünür.",
    "settings.kpi.loadError": "Hedef listesi alınamadı.",
    "settings.kpi.empty":
      "Henüz hedef yok. Yukarıdaki form ile ilk KPI hedefinizi ekleyin.",
    "settings.kpi.targetLabel": "Hedef:",
    "settings.kpi.deleteConfirm": "Hedefi silmek istediğinizden emin misiniz?",
    "settings.kpi.deleted": "Hedef silindi.",
    "settings.kpi.selectMetric": "Metric seçin.",
    "settings.kpi.targetMustBeNumber": "Hedef sayı olmalı.",
    "settings.kpi.added": "Hedef eklendi.",
    "settings.kpi.duplicate": "Aynı metrik + dönem için hedef zaten var.",
    "settings.kpi.newGoal": "Yeni hedef",
    "settings.kpi.metric": "Metric",
    "settings.kpi.metricPlaceholder": "Metric seçin…",
    "settings.kpi.targetValue": "Hedef değer",
    "settings.kpi.period": "Dönem",
    "settings.kpi.startDate": "Başlangıç",
    "settings.kpi.endDate": "Bitiş",
    "settings.kpi.notes": "Not (opsiyonel)",
    "settings.kpi.notesPlaceholder": "Bu hedefin arkasındaki bağlam…",
    "settings.kpi.addGoal": "Hedef ekle",
    "settings.kpi.period.weekly": "Haftalık",
    "settings.kpi.period.monthly": "Aylık",
    "settings.kpi.period.quarterly": "Üç Aylık",
    "settings.kpi.period.yearly": "Yıllık",

    // --- scheduled-briefings ---
    "settings.briefings.title": "Otomatik Brifingler",
    "settings.briefings.subtitle":
      "Haftalık veya aylık tetiklenen executive briefing planları. Sistem her 5 dakikada due olanları kontrol eder, üretir ve recipient'ların dashboard'una düşer.",
    "settings.briefings.loadError": "Plan listesi alınamadı.",
    "settings.briefings.empty": "Henüz scheduled briefing yok.",
    "settings.briefings.weekly": "Haftalık",
    "settings.briefings.monthly": "Aylık",
    "settings.briefings.next": "Sonraki:",
    "settings.briefings.last": "Son:",
    "settings.briefings.recipientsUsers": "Recipient: {n} kullanıcı",
    "settings.briefings.recipientsEmails": "+ {n} email",
    "settings.briefings.statusOk": "Son çalışma OK",
    "settings.briefings.statusFailed": "Son çalışma başarısız",
    "settings.briefings.statusNever": "Henüz çalışmadı",
    "settings.briefings.enabled": "Plan etkinleştirildi.",
    "settings.briefings.paused": "Plan duraklatıldı.",
    "settings.briefings.pause": "Duraklat",
    "settings.briefings.enable": "Etkinleştir",
    "settings.briefings.generated": "Brifing üretildi.",
    "settings.briefings.generateFailed": "Brifing üretilemedi: {error}",
    "settings.briefings.unknownError": "bilinmeyen hata",
    "settings.briefings.sendNow": "Şimdi gönder",
    "settings.briefings.deleteConfirm":
      "Planı silmek istediğinizden emin misiniz?",
    "settings.briefings.deleted": "Plan silindi.",
    "settings.briefings.newSchedule": "Yeni plan",
    "settings.briefings.added": "Plan eklendi.",
    "settings.briefings.periodLabel": "Periyot",
    "settings.briefings.dayLabel": "Gün",
    "settings.briefings.hourLabel": "Saat (TR saati)",
    "settings.briefings.emailRecipients":
      "Email recipient'lar (virgül veya yeni satır)",
    "settings.briefings.smtpHelp":
      "SMTP yapılandırılmadıysa email gönderimi atlanır; brifing hâlâ executive_briefings tablosuna düşer.",
    "settings.briefings.addSchedule": "Plan ekle",
    "settings.briefings.dayFallback": "gün {n}",
    "settings.briefings.dayOfMonth": "{n}. gün",
    "settings.briefings.weekday.mon": "Pazartesi",
    "settings.briefings.weekday.tue": "Salı",
    "settings.briefings.weekday.wed": "Çarşamba",
    "settings.briefings.weekday.thu": "Perşembe",
    "settings.briefings.weekday.fri": "Cuma",
    "settings.briefings.weekday.sat": "Cumartesi",
    "settings.briefings.weekday.sun": "Pazar",

    // --- sla-rules ---
    "settings.sla.title": "SLA Kuralları",
    "settings.sla.subtitle":
      "Belirlenen koşullara uyan analiz veya Ticket'lar için yanıt/çözüm sürelerini izle. Şu an sadece \"Uyarı\" aksiyonu aktif; Ticket oluşturma ve e-posta bildirimi ileriki sprint'lerde devreye girecek.",
    "settings.sla.addRule": "Kural ekle",
    "settings.sla.showInactive": "Devre dışı kuralları göster",
    "settings.sla.ruleCount": "{n} kural",
    "settings.sla.loadError": "Kurallar yüklenemedi.",
    "settings.sla.empty": 'Henüz SLA kuralı yok. "Kural ekle" ile ilkini tanımlayın.',
    "settings.sla.actionNotActive": "(bu aksiyon henüz aktif değil)",
    "settings.sla.conditionLabel": "Koşul:",
    "settings.sla.allAnalyses": "tüm analizler",
    "settings.sla.thresholdLabel": "Eşik:",
    "settings.sla.ruleDeactivated": "Kural devre dışı bırakıldı.",
    "settings.sla.condPriority": "öncelik={value}",
    "settings.sla.condCategory": "kategori={n} kod",
    "settings.sla.condPerspective": "perspektif={n} kod",
    "settings.sla.condNps": "NPS≤{n}",
    "settings.sla.thrResponse": "yanıt {value}",
    "settings.sla.thrResolution": "çözüm {value}",
    "settings.sla.unitMin": "dk",
    "settings.sla.unitHour": "sa",
    "settings.sla.unitDay": "g",
    "settings.sla.nameRequired": "İsim boş olamaz.",
    "settings.sla.thresholdRequired":
      "Yanıt veya çözüm süresinden en az birini girin.",
    "settings.sla.responsePositive": "Yanıt süresi pozitif bir sayı olmalı.",
    "settings.sla.resolutionPositive": "Çözüm süresi pozitif bir sayı olmalı.",
    "settings.sla.npsRange": "NPS eşiği 0 ile 10 arası olmalı.",
    "settings.sla.createTitle": "Yeni SLA Kuralı",
    "settings.sla.createDesc":
      "Yanıt veya çözüm sürelerinden en az biri zorunludur.",
    "settings.sla.ruleAdded": "Kural eklendi.",
    "settings.sla.addFailed": "Kural eklenemedi.",
    "settings.sla.editDesc": "SLA kuralını düzenle.",
    "settings.sla.ruleUpdated": "Kural güncellendi.",
    "settings.sla.priority.low": "Düşük",
    "settings.sla.priority.normal": "Normal",
    "settings.sla.priority.high": "Yüksek",
    "settings.sla.priority.urgent": "Acil",
    "settings.sla.nameField": "İsim",
    "settings.sla.namePlaceholder": "Örn. Acil Ticket — kritik yanıt SLA",
    "settings.sla.priorityMatch": "Öncelik (eşleşme)",
    "settings.sla.all": "(tümü)",
    "settings.sla.npsMax": "NPS eşiği (en fazla)",
    "settings.sla.categoryCodes": "Kategori kodları (virgülle)",
    "settings.sla.validCodes": "Geçerli kodlar: {codes}",
    "settings.sla.moreCount": " +{n} daha",
    "settings.sla.responseMinutes": "Yanıt süresi (dakika)",
    "settings.sla.resolutionMinutes": "Çözüm süresi (dakika)",
    "settings.sla.action": "Aksiyon",
    "settings.sla.comingSoon": " (yakında)",
    "settings.sla.actionFutureHelp":
      "Bu aksiyon ileriki sprint'te aktive olacak; şimdiden kuralı tanımlayabilirsiniz.",
    "settings.sla.activeCheckbox": "Etkin",
    "settings.sla.dispatchTitle": "SLA webhook gönderim modu",
    "settings.sla.automatic": "Otomatik",
    "settings.sla.manual": "Manuel",
    "settings.sla.dispatchAutoDesc":
      "Otomatik mod: Slack/Teams webhook'ları SLA ihlal anında doğrudan gönderilir.",
    "settings.sla.dispatchManualDesc":
      "Manuel mod: webhook'lar /pending-webhooks sayfasında bekler, operatör gönderir.",
    "settings.sla.switchToManual": "Manuel'e geç",
    "settings.sla.switchToAuto": "Otomatik'e geri dön",
    "settings.sla.dispatchChangeFailed": "Gönderim modu değişikliği başarısız.",
    "settings.sla.manualConfirmTitle": "Manuel moda geç?",
    "settings.sla.manualConfirmDesc1":
      "Bu mod aktifken SLA ihlal anında webhook'lar",
    "settings.sla.manualConfirmDescStrong": " doğrudan gönderilmez",
    "settings.sla.manualConfirmDesc2":
      ". Bekleyen Bildirimler sayfasında listelenir; gönderim için her birini operatör onaylamalıdır.",
    "settings.sla.switchToManualConfirm": "Manuel moda geç",

    // --- ticket-routing (kategori bazlı yönlendirme + e-posta outbox) ---
    "settings.index.ticketRouting.title": "Ticket Yönlendirme",
    "settings.index.ticketRouting.desc":
      "Kategori bazlı otomatik atama + e-posta bildirimi.",
    "settings.ticketRouting.title": "Ticket Yönlendirme",
    "settings.ticketRouting.subtitle":
      "Otomatik açılan ticket'lar kategoriye göre bir sorumluya atanır ve e-posta bildirimi gönderilir.",
    "settings.ticketRouting.loadError": "Kurallar yüklenemedi.",
    "settings.ticketRouting.empty":
      "Henüz yönlendirme kuralı yok. Aşağıdaki formdan ilkini tanımlayın.",
    "settings.ticketRouting.colCategory": "Kategori",
    "settings.ticketRouting.colEmail": "Bildirim e-postası",
    "settings.ticketRouting.colAssignee": "Atanan kullanıcı",
    "settings.ticketRouting.colSla": "SLA",
    "settings.ticketRouting.colActive": "Aktif",
    "settings.ticketRouting.noAssignee": "(atama yok)",
    "settings.ticketRouting.slaHoursValue": "{n} saat",
    "settings.ticketRouting.activeToggleAria": "Kuralı aç/kapat",
    "settings.ticketRouting.ruleEnabled": "Kural etkinleştirildi.",
    "settings.ticketRouting.ruleDisabled": "Kural devre dışı bırakıldı.",
    "settings.ticketRouting.ruleDeleted": "Kural devre dışı bırakıldı.",
    "settings.ticketRouting.newRule": "Yeni kural",
    "settings.ticketRouting.categoryPlaceholder": "Kategori seçin",
    "settings.ticketRouting.noAvailableCategories":
      "Tüm kategoriler için kural tanımlı.",
    "settings.ticketRouting.emailPlaceholder": "destek@sirket.com",
    "settings.ticketRouting.assigneeOptional": "Atanan kullanıcı (opsiyonel)",
    "settings.ticketRouting.slaOptional": "SLA (saat, opsiyonel)",
    "settings.ticketRouting.categoryRequired": "Kategori seçin.",
    "settings.ticketRouting.emailInvalid": "Geçerli bir e-posta girin.",
    "settings.ticketRouting.slaPositive": "SLA saati pozitif bir sayı olmalı.",
    "settings.ticketRouting.ruleAdded": "Kural eklendi.",
    "settings.ticketRouting.addFailed": "Kural eklenemedi.",
    "settings.ticketRouting.duplicateCategory":
      "Bu kategori için kural zaten var.",
    "settings.ticketRouting.outboxTitle": "Son e-posta bildirimleri",
    "settings.ticketRouting.outboxError": "Bildirim listesi alınamadı.",
    "settings.ticketRouting.outboxEmpty": "Henüz e-posta bildirimi yok.",
    "settings.ticketRouting.outboxDate": "Tarih",
    "settings.ticketRouting.outboxRecipient": "Alıcı",
    "settings.ticketRouting.outboxSubject": "Konu",
    "settings.ticketRouting.outboxStatus": "Durum",
    "settings.ticketRouting.eventTicketOpened": "ticket açıldı",
    "settings.ticketRouting.eventSlaBreach": "SLA ihlali",
    "settings.ticketRouting.statusPending": "Bekliyor",
    "settings.ticketRouting.statusSent": "Gönderildi",
    "settings.ticketRouting.statusFailed": "Başarısız",
    "settings.ticketRouting.smtpPendingNote":
      "E-postalar SMTP yapılandırılana kadar kuyrukta bekler.",

    // --- taxonomies (şikayet kategorileri) ---
    "settings.taxonomies.title": "Şikayet Kategorileri",
    "settings.taxonomies.subtitle":
      "Kuruma özgü şirket-perspektifi taksonomisi. Sistem kategorileri kalıcıdır; etiket ve anahtar kelimeleri düzenlenebilir, ama silmek yerine devre dışı bırakılır.",
    "settings.taxonomies.addCategory": "Kategori ekle",
    "settings.taxonomies.searchPlaceholder": "Etiket veya kod ara…",
    "settings.taxonomies.showInactive": "Devre dışı kategorileri göster",
    "settings.taxonomies.recordCount": "{n} kayıt",
    "settings.taxonomies.loadError": "Taksonomi yüklenemedi.",
    "settings.taxonomies.noMatch": "Eşleşen kategori yok.",
    "settings.taxonomies.empty": "Kategori yok.",
    "settings.taxonomies.system": "Sistem",
    "settings.taxonomies.parentLabel": "üst:",
    "settings.taxonomies.moreKeywords": "+{n} daha…",
    "settings.taxonomies.deactivate": "Devre dışı bırak",
    "settings.taxonomies.deactivated": "Kategori devre dışı bırakıldı.",
    "settings.taxonomies.restore": "Geri yükle",
    "settings.taxonomies.restored": "Kategori geri yüklendi.",
    "settings.taxonomies.restoreFailed": "Geri yükleme başarısız.",
    "settings.taxonomies.createTitle": "Yeni Kategori",
    "settings.taxonomies.createDesc":
      "Kod snake_case (a-z, 0-9, alt çizgi); etiket Türkçe.",
    "settings.taxonomies.code": "Kod",
    "settings.taxonomies.codeInvalid":
      "Kod snake_case olmalı (lowercase + rakam + alt çizgi).",
    "settings.taxonomies.codeInUse": "Bu kod zaten kullanılıyor.",
    "settings.taxonomies.label": "Etiket",
    "settings.taxonomies.labelPlaceholder": "Örn. Beklenmeyen Konu",
    "settings.taxonomies.parentCategory": "Üst kategori (opsiyonel)",
    "settings.taxonomies.primaryCategory": "Ana kategori (opsiyonel)",
    "settings.taxonomies.primaryCategoryHelp":
      "Bu alt kategori panoda hangi ana kategorinin altında gruplanacak? Sayımlar yorum kayıtlarından gelir; bu eşleme yalnız gruplama ve sınıflandırıcı için kullanılır.",
    "settings.taxonomies.none": "(yok)",
    "settings.taxonomies.added": "Kategori eklendi.",
    "settings.taxonomies.addFailed": "Kategori eklenemedi.",
    "settings.taxonomies.systemCategory": "(Sistem kategorisi)",
    "settings.taxonomies.updated": "Kategori güncellendi.",
    "settings.taxonomies.keywords": "Anahtar kelimeler",
    "settings.taxonomies.keywordTooLong": "Anahtar kelime 64 karakteri aşamaz.",
    "settings.taxonomies.keywordMax": "En fazla 50 anahtar kelime.",
    "settings.taxonomies.keywordDeleteAria": "{kw} sil",
    "settings.taxonomies.keywordPlaceholder": "kelime, virgülle ayır…",
    "settings.taxonomies.keywordHelp":
      "Enter veya virgülle ekle; otomatik küçük harfe çevrilir. {n}/50",

    // --- taxonomies: "Yapay Zekâ ile Öner" (WS1 onboarding) ---
    "settings.taxonomies.aiSuggest.trigger": "Yapay Zekâ ile Öner",
    "settings.taxonomies.aiSuggest.title": "Yapay Zekâ ile Kategori Önerisi",
    "settings.taxonomies.aiSuggest.desc":
      "Sektörünüze, şirket profilinize ve son yorumlarınıza bakarak kuruma özel kategori önerisi üretir. Öneri hemen uygulanmaz — seçtiğiniz alt küme sizin onayınızla yazılır.",
    "settings.taxonomies.aiSuggest.intro":
      "Öneri oluşturmak için aşağıdaki butona tıklayın.",
    "settings.taxonomies.aiSuggest.suggestButton": "Öner",
    "settings.taxonomies.aiSuggest.loading": "Öneri hazırlanıyor…",
    "settings.taxonomies.aiSuggest.noCredentials":
      "Aktif LLM API anahtarı tanımlanmamış. Ayarlar > Entegrasyonlar üzerinden ekleyin.",
    "settings.taxonomies.aiSuggest.providerUnavailable":
      "LLM sağlayıcı hatası, lütfen tekrar deneyin.",
    "settings.taxonomies.aiSuggest.suggestFailed": "Öneri oluşturulamadı.",
    "settings.taxonomies.aiSuggest.addKey": "Anahtar ekle",
    "settings.taxonomies.aiSuggest.empty":
      "Bu profil için önerilecek yeni kategori bulunamadı.",
    "settings.taxonomies.aiSuggest.topCategoriesTitle": "Yeni ana kategoriler",
    "settings.taxonomies.aiSuggest.subcategoriesTitle": "Alt kategoriler",
    "settings.taxonomies.aiSuggest.subOf": "üst: {parent}",
    "settings.taxonomies.aiSuggest.disableTitle":
      "Kapatılması önerilen global kategoriler",
    "settings.taxonomies.aiSuggest.apply": "Seçilenleri Uygula ({n})",
    "settings.taxonomies.aiSuggest.applied": "{n} öğe uygulandı.",
    "settings.taxonomies.aiSuggest.applyFailed": "Uygulama başarısız.",
    "settings.taxonomies.aiSuggest.parentRequired":
      "Bu alt kategori için '{parent}' ana kategorisi de seçilmeli.",

    // --- ilk analiz: kategori kurulumu ---
    "settings.categorySetup.title": "Kategori yapısını onaylayın",
    "settings.categorySetup.desc":
      "İlk analiziniz, kurumunuza uygun kategoriler belirlenene kadar bekliyor.",
    "settings.categorySetup.intro":
      "Her kurumun mesajları farklıdır. Analiz bekleyen verinizden örnek alıp kurumunuza özel bir kategori yapısı önerdik. Uygun bulduklarınızı seçin; analiz bu yapıyla başlar.",
    "settings.categorySetup.loading": "Durum yükleniyor…",
    "settings.categorySetup.suggesting":
      "Verinizden örnek alınıyor ve kategori önerisi hazırlanıyor. Bu yaklaşık bir dakika sürebilir…",
    "settings.categorySetup.suggestFailedHint":
      "Yeniden deneyebilir ya da varsayılan kategorilerle devam edebilirsiniz.",
    "settings.categorySetup.noChange":
      "Verinize göre varsayılan kategoriler yeterli görünüyor; ek bir öneri yok.",
    "settings.categorySetup.applyAndStart": "Seçilenleri uygula ve analizi başlat ({n})",
    "settings.categorySetup.startAnalysis": "Analizi başlat",
    "settings.categorySetup.continueDefault": "Varsayılan kategorilerle devam et",
    "settings.categorySetup.suggestAgain": "Yeniden öner",
    "settings.categorySetup.retry": "Tekrar dene",
    "settings.categorySetup.editLater":
      "Kategorileri daha sonra Ayarlar > Taksonomiler sayfasından değiştirebilirsiniz.",
    "settings.categorySetup.started": "Karar kaydedildi, analiz başlatılıyor.",
    "settings.categorySetup.decideFailed": "Karar kaydedilemedi. Lütfen yeniden deneyin.",
    "settings.categorySetup.waitingTitle": "İlk analiz kategori onayı bekliyor",
    "settings.categorySetup.memberNotice":
      "Analizin başlaması için bir kurum yöneticisinin kategori yapısını onaylaması gerekiyor.",
    "settings.categorySetup.bannerAdmin":
      "{n} kayıt analiz edilmeyi bekliyor. Önce kurumunuza özel kategori önerilerini gözden geçirin.",
    "settings.categorySetup.review": "Önerileri gör",
    "settings.categorySetup.sample.pending":
      "Öneri, analiz bekleyen verinizden alınan {n} örnek mesaja dayanıyor.",
    "settings.categorySetup.sample.reviews": "Öneri, kayıtlı {n} yoruma dayanıyor.",
    "settings.categorySetup.sample.none":
      "Örnek mesaj okunamadı; öneri yalnız kurum profilinize dayanıyor.",
    "settings.categorySetup.share": "yaklaşık %{n}",
    "settings.categorySetup.keptTitle": "Korunan global kategoriler",

    // --- users (kullanıcılar) ---
    "settings.users.title": "Kullanıcılar",
    "settings.users.subtitle":
      "Kuruma kayıtlı kullanıcılar ve bekleyen davetler.",
    "settings.users.currentMembers": "Mevcut üyeler",
    "settings.users.membersError": "Üye listesi alınamadı.",
    "settings.users.noMembers": "Henüz üye yok.",
    "settings.users.emailRequired": "E-posta zorunlu.",
    "settings.users.noActiveOrg": "Aktif kurum bulunamadı.",
    "settings.users.inviteCreated": "Davet oluşturuldu.",
    "settings.users.inviteExists": "Bu e-posta için açık davet zaten var.",
    "settings.users.newInvite": "Yeni davet gönder",
    "settings.users.email": "E-posta",
    "settings.users.emailPlaceholder": "kullanici@sirket.com",
    "settings.users.role": "Rol",
    "settings.users.send": "Gönder",
    "settings.users.invite": "Davet et",
    "settings.users.inviteLinkLabel":
      "{email} için davet bağlantısı (tek seferlik):",
    "settings.users.copy": "Kopyala",
    "settings.users.copied": "Kopyalandı.",
    "settings.users.inviteLinkHelp":
      "Bu bağlantıyı şimdi davet ettiğiniz kişiye iletin — kapatınca bir daha gösterilmez.",
    "settings.users.pendingInvites": "Bekleyen davetler",
    "settings.users.invitesError": "Davet listesi alınamadı.",
    "settings.users.noPending": "Bekleyen davet yok.",
    "settings.users.expiresLabel": "Son geçerlilik:",
    "settings.users.revokeConfirm":
      "Daveti iptal etmek istediğinizden emin misiniz?",
    "settings.users.revoked": "Davet iptal edildi.",
    "settings.users.role.admin": "Yönetici",
    "settings.users.role.analyst": "Analist",
    "settings.users.role.viewer": "İzleyici",

    // --- business-dimensions ---
    "settings.dimensions.title": "İş Boyutları",
    "settings.dimensions.subtitle":
      "Review'ları segment, ürün, kanal, müşteri kademesi gibi boyutlar üzerinden kırın. Her boyut bağımsız aç/kapat.",
    "settings.dimensions.active": "Aktif",
    "settings.dimensions.displayName": "Görünen ad",
    "settings.dimensions.csvMapping": "CSV kolon eşleşmesi (opsiyonel)",
    "settings.dimensions.csvPlaceholder": "örn: musteri_segmenti",
    "settings.dimensions.allowedValues": "İzin verilen değerler (virgülle)",
    "settings.dimensions.allowedHelp":
      "Boş bırakılırsa serbest metin kabul edilir.",
    "settings.dimensions.saved": "Boyut kaydedildi.",
    "settings.dimensions.deleteConfirm": "Boyut konfigürasyonunu sil?",
    "settings.dimensions.deleted": "Silindi.",
    "settings.dimensions.default.segment": "Müşteri Segmenti",
    "settings.dimensions.default.productLine": "Ürün Grubu",
    "settings.dimensions.default.channel": "Kanal",
    "settings.dimensions.default.customerTier": "Müşteri Kademesi",

    // --- 2026-08-21 — Operasyonel Veri Eşlemeleri (fact-mappings) ---
    "settings.factMappings.title": "Operasyonel Veri Eşlemeleri",
    "settings.factMappings.subtitle":
      "SLA, CSAT, efor, tazmin ve teslimat alanlarını CSV yükleme kolonlarınızla eşleyin. Boş bırakılan bir alan o operasyonel veriyi devre dışı bırakır.",
    "settings.factMappings.saved": "Operasyonel veri eşlemeleri kaydedildi.",
    "settings.factMappings.slaResolutionStatus": "Çözüm SLA Durumu",
    "settings.factMappings.slaFirstResponseStatus": "İlk Yanıt SLA Durumu",
    "settings.factMappings.resolutionTime": "Çözüm Süresi",
    "settings.factMappings.firstResponseTime": "İlk Yanıt Süresi",
    "settings.factMappings.csat": "Anket (CSAT)",
    "settings.factMappings.agentInteractions": "Temsilci Etkileşimleri",
    "settings.factMappings.customerInteractions": "Müşteri Etkileşimleri",
    "settings.factMappings.compensationStatus": "Tazmin Onay Durumu",
    "settings.factMappings.freightCost": "Navlun Bedeli",
    "settings.factMappings.goodsCost": "Mal Bedeli",
    "settings.factMappings.refundReason": "İade Sebebi",
    "settings.factMappings.deliveryStatus": "Teslimat Durumu",
    "settings.factMappings.deliveryDetail": "Teslimat Durumu Detayı",
  },
  en: {
    // --- common (within settings) ---
    "settings.common.saving": "Saving…",
    "settings.common.delete": "Delete",
    "settings.common.edit": "Edit",
    "settings.common.add": "Add",
    "settings.common.disabled": "Disabled",
    "settings.common.optional": "(optional)",
    "settings.common.reorderFailed": "Failed to save ordering.",
    "settings.common.dragHandle": "Reorder handle",
    "settings.common.actionFailed": "Action failed.",
    "settings.common.updateFailed": "Update failed.",
    "settings.common.formInvalid": "Form is invalid.",
    "settings.common.dismiss": "Cancel",

    // --- index ---
    "settings.index.title": "Settings",
    "settings.index.subtitle":
      "Organization configuration — automation policy, category taxonomy.",
    "settings.index.loadError": "Failed to load settings.",
    "settings.index.profile.title": "Company Profile",
    "settings.index.profile.desc":
      "Industry, size, and business description — context for strategy reports.",
    "settings.index.integrations.title": "AI Model",
    "settings.index.integrations.desc":
      "The model and API keys configured for your organization — managed by IMGA.",
    "settings.index.prompts.title": "AI Prompts",
    "settings.index.prompts.desc":
      "Edit the SWOT, OKR, Executive Summary, and review-classification prompts — no deploy required.",
    "settings.index.taxonomies.title": "Complaint Categories",
    "settings.index.taxonomies.desc":
      "Company-perspective taxonomy — labels, keywords, ordering.",
    "settings.index.sla.title": "SLA Rules",
    "settings.index.sla.desc":
      "Manage response/resolution times by condition (warning is active for now).",
    "settings.index.kpi.title": "KPI Goals",
    "settings.index.kpi.desc":
      "Set periodic goals for NPS / volume / manual-review rate; dashboard cards measure achievement against this number.",
    "settings.index.engagement.title": "Engagement Rate",
    "settings.index.engagement.desc":
      "Enter your monthly transaction counts; the system computes and rates the review/transaction ratio.",
    "settings.index.dimensions.title": "Business Dimensions",
    "settings.index.dimensions.desc":
      "Segment / product line / channel / customer tier — CSV upload mapping + dashboard breakdown.",
    "settings.index.users.title": "Users",
    "settings.index.users.desc":
      "Organization members + sending / canceling invitations.",
    "settings.index.briefings.title": "Scheduled Briefings",
    "settings.index.briefings.desc":
      'Weekly / monthly automatic executive briefing; recipient list + manual "Send now" test.',

    // --- profile ---
    "settings.profile.title": "Company Profile",
    "settings.profile.subtitle":
      "This information is fed into strategic report prompts (SWOT, OKR); analysis is customized by industry and size.",
    "settings.profile.loadError": "Failed to load profile.",
    "settings.profile.industry": "Industry",
    "settings.profile.industryPlaceholder": "Select industry",
    "settings.profile.industryOther": "Industry (free text)",
    "settings.profile.industryOtherPlaceholder": "e.g. Jewelry",
    "settings.profile.requiredSuffix": " — this field is required",
    "settings.profile.companySize": "Company size",
    "settings.profile.companySizePlaceholder": "Select size",
    "settings.profile.businessDescription": "Business description",
    "settings.profile.businessDescriptionPlaceholder":
      "What product/service do you offer, and who do you target?",
    "settings.profile.saved": "Profile saved.",
    "settings.profile.invalidField": "Invalid field: {detail}",
    "settings.profile.saveFailed": "Save failed.",

    // --- terminology dictionary (shared by profile + tenant-create wizard) ---
    "settings.terminology.label": "Terminology dictionary",
    "settings.terminology.help":
      "Terms specific to your organization (product names, internal jargon, etc.) — kept verbatim in classification and report text, never replaced with a synonym.",
    "settings.terminology.termPlaceholder": "Term",
    "settings.terminology.notePlaceholder": "Note (optional)",
    "settings.terminology.termLabel": "Term",
    "settings.terminology.noteLabel": "Note",
    "settings.terminology.removeAria": "Remove term",
    "settings.terminology.add": "Add term",
    "settings.terminology.count": "{n} / {max} terms",
    "settings.terminology.aiNote": "These terms are preserved verbatim in AI-generated output.",

    // --- integrations (AI connection — read-only since 2026-08-09;
    // management lives on the IMGA / super-admin side) ---
    "settings.integrations.title": "AI Model",
    "settings.integrations.subtitle":
      "The AI provider and model configured for your organization. The full key is never shown on screen — only a preview of the last 4 characters.",
    "settings.integrations.managedTitle": "Managed by IMGA",
    "settings.integrations.managedDesc":
      "The AI model and API keys are managed by IMGA. Contact the IMGA team if a change is needed.",
    "settings.integrations.loadError": "Failed to load the configuration.",
    "settings.integrations.empty":
      "No AI connection has been configured for this organization yet. It will appear here once the IMGA team sets one up.",
    "settings.integrations.primary": "Primary",
    "settings.integrations.backup": "Backup {n}",
    "settings.integrations.statusActive": "Active",
    "settings.integrations.statusInactive": "Disabled",
    "settings.integrations.lastFailed": "Last failure: {date}",
    "settings.integrations.warning": "caution",
    "settings.integrations.modelField": "Model",
    "settings.integrations.modelDefault": "Default model",

    // --- engagement (katılım oranı) ---
    "settings.engagement.title": "Engagement Rate",
    "settings.engagement.subtitle":
      "Enter your monthly transaction count; the system counts that month's reviews and computes the engagement rate (reviews / transactions).",
    "settings.engagement.loadError": "Failed to load the engagement table.",
    "settings.engagement.noData": "Not entered",
    "settings.engagement.deleteConfirm":
      "Are you sure you want to delete this month's transaction count?",
    "settings.engagement.deleted": "Record deleted.",
    "settings.engagement.saved": "Transaction count saved.",
    "settings.engagement.countMustBeInteger": "Transaction count must be an integer of 0 or more.",
    "settings.engagement.col.month": "Month",
    "settings.engagement.col.transactions": "Transactions",
    "settings.engagement.col.reviews": "Reviews",
    "settings.engagement.col.pct": "Engagement %",
    "settings.engagement.col.rating": "Rating",
    "settings.engagement.col.actions": "Actions",
    "settings.engagement.form.title": "Monthly transaction count",
    "settings.engagement.form.help": "Re-entering the same month updates the previous value.",
    "settings.engagement.form.month": "Month",
    "settings.engagement.form.transactions": "Transaction count",
    "settings.engagement.form.notes": "Note (optional)",
    "settings.engagement.form.notesPlaceholder": "Source, reason for revision…",
    "settings.engagement.form.submit": "Save",
    "settings.engagement.bands.title": "Rating bands",
    "settings.engagement.bands.managedByImga": "Bands are set by IMGA based on your sector.",
    "settings.engagement.csv.download": "Download CSV",
    "settings.engagement.csv.header": "Month;Transactions;Reviews;Engagement %;Rating",

    // --- kpi-goals ---
    "settings.kpi.title": "KPI Goals",
    "settings.kpi.subtitle":
      "Set metric-based period goals for the organization. They appear as an achievement percentage on dashboard cards and in executive briefings.",
    "settings.kpi.loadError": "Failed to load goal list.",
    "settings.kpi.empty":
      "No goals yet. Add your first KPI goal using the form above.",
    "settings.kpi.targetLabel": "Target:",
    "settings.kpi.deleteConfirm": "Are you sure you want to delete this goal?",
    "settings.kpi.deleted": "Goal deleted.",
    "settings.kpi.selectMetric": "Select a metric.",
    "settings.kpi.targetMustBeNumber": "Target must be a number.",
    "settings.kpi.added": "Goal added.",
    "settings.kpi.duplicate":
      "A goal for the same metric + period already exists.",
    "settings.kpi.newGoal": "New goal",
    "settings.kpi.metric": "Metric",
    "settings.kpi.metricPlaceholder": "Select a metric…",
    "settings.kpi.targetValue": "Target value",
    "settings.kpi.period": "Period",
    "settings.kpi.startDate": "Start",
    "settings.kpi.endDate": "End",
    "settings.kpi.notes": "Note (optional)",
    "settings.kpi.notesPlaceholder": "Context behind this goal…",
    "settings.kpi.addGoal": "Add goal",
    "settings.kpi.period.weekly": "Weekly",
    "settings.kpi.period.monthly": "Monthly",
    "settings.kpi.period.quarterly": "Quarterly",
    "settings.kpi.period.yearly": "Yearly",

    // --- scheduled-briefings ---
    "settings.briefings.title": "Automatic Briefings",
    "settings.briefings.subtitle":
      "Weekly or monthly triggered executive briefing schedules. The system checks for due ones every 5 minutes, generates them, and delivers them to recipients' dashboards.",
    "settings.briefings.loadError": "Failed to load schedule list.",
    "settings.briefings.empty": "No scheduled briefings yet.",
    "settings.briefings.weekly": "Weekly",
    "settings.briefings.monthly": "Monthly",
    "settings.briefings.next": "Next:",
    "settings.briefings.last": "Last:",
    "settings.briefings.recipientsUsers": "Recipients: {n} user(s)",
    "settings.briefings.recipientsEmails": "+ {n} email(s)",
    "settings.briefings.statusOk": "Last run OK",
    "settings.briefings.statusFailed": "Last run failed",
    "settings.briefings.statusNever": "Not run yet",
    "settings.briefings.enabled": "Schedule enabled.",
    "settings.briefings.paused": "Schedule paused.",
    "settings.briefings.pause": "Pause",
    "settings.briefings.enable": "Enable",
    "settings.briefings.generated": "Briefing generated.",
    "settings.briefings.generateFailed": "Briefing generation failed: {error}",
    "settings.briefings.unknownError": "unknown error",
    "settings.briefings.sendNow": "Send now",
    "settings.briefings.deleteConfirm":
      "Are you sure you want to delete this schedule?",
    "settings.briefings.deleted": "Schedule deleted.",
    "settings.briefings.newSchedule": "New schedule",
    "settings.briefings.added": "Schedule added.",
    "settings.briefings.periodLabel": "Period",
    "settings.briefings.dayLabel": "Day",
    "settings.briefings.hourLabel": "Hour (TR time)",
    "settings.briefings.emailRecipients":
      "Email recipients (comma or new line)",
    "settings.briefings.smtpHelp":
      "If SMTP is not configured, email sending is skipped; the briefing still lands in the executive_briefings table.",
    "settings.briefings.addSchedule": "Add schedule",
    "settings.briefings.dayFallback": "day {n}",
    "settings.briefings.dayOfMonth": "day {n}",
    "settings.briefings.weekday.mon": "Monday",
    "settings.briefings.weekday.tue": "Tuesday",
    "settings.briefings.weekday.wed": "Wednesday",
    "settings.briefings.weekday.thu": "Thursday",
    "settings.briefings.weekday.fri": "Friday",
    "settings.briefings.weekday.sat": "Saturday",
    "settings.briefings.weekday.sun": "Sunday",

    // --- sla-rules ---
    "settings.sla.title": "SLA Rules",
    "settings.sla.subtitle":
      'Track response/resolution times for analyses or Tickets that match the defined conditions. Only the "Warning" action is active for now; Ticket creation and email notification will come in future sprints.',
    "settings.sla.addRule": "Add rule",
    "settings.sla.showInactive": "Show inactive rules",
    "settings.sla.ruleCount": "{n} rule(s)",
    "settings.sla.loadError": "Failed to load rules.",
    "settings.sla.empty": 'No SLA rules yet. Define the first one with "Add rule".',
    "settings.sla.actionNotActive": "(this action is not active yet)",
    "settings.sla.conditionLabel": "Condition:",
    "settings.sla.allAnalyses": "all analyses",
    "settings.sla.thresholdLabel": "Threshold:",
    "settings.sla.ruleDeactivated": "Rule deactivated.",
    "settings.sla.condPriority": "priority={value}",
    "settings.sla.condCategory": "category={n} code(s)",
    "settings.sla.condPerspective": "perspective={n} code(s)",
    "settings.sla.condNps": "NPS≤{n}",
    "settings.sla.thrResponse": "response {value}",
    "settings.sla.thrResolution": "resolution {value}",
    "settings.sla.unitMin": "m",
    "settings.sla.unitHour": "h",
    "settings.sla.unitDay": "d",
    "settings.sla.nameRequired": "Name cannot be empty.",
    "settings.sla.thresholdRequired":
      "Enter at least one of response or resolution time.",
    "settings.sla.responsePositive":
      "Response time must be a positive number.",
    "settings.sla.resolutionPositive":
      "Resolution time must be a positive number.",
    "settings.sla.npsRange": "NPS threshold must be between 0 and 10.",
    "settings.sla.createTitle": "New SLA Rule",
    "settings.sla.createDesc":
      "At least one of response or resolution time is required.",
    "settings.sla.ruleAdded": "Rule added.",
    "settings.sla.addFailed": "Failed to add rule.",
    "settings.sla.editDesc": "Edit SLA rule.",
    "settings.sla.ruleUpdated": "Rule updated.",
    "settings.sla.priority.low": "Low",
    "settings.sla.priority.normal": "Normal",
    "settings.sla.priority.high": "High",
    "settings.sla.priority.urgent": "Urgent",
    "settings.sla.nameField": "Name",
    "settings.sla.namePlaceholder": "e.g. Urgent Ticket — critical response SLA",
    "settings.sla.priorityMatch": "Priority (match)",
    "settings.sla.all": "(all)",
    "settings.sla.npsMax": "NPS threshold (max)",
    "settings.sla.categoryCodes": "Category codes (comma-separated)",
    "settings.sla.validCodes": "Valid codes: {codes}",
    "settings.sla.moreCount": " +{n} more",
    "settings.sla.responseMinutes": "Response time (minutes)",
    "settings.sla.resolutionMinutes": "Resolution time (minutes)",
    "settings.sla.action": "Action",
    "settings.sla.comingSoon": " (coming soon)",
    "settings.sla.actionFutureHelp":
      "This action will be activated in a future sprint; you can define the rule now.",
    "settings.sla.activeCheckbox": "Active",
    "settings.sla.dispatchTitle": "SLA webhook dispatch mode",
    "settings.sla.automatic": "Automatic",
    "settings.sla.manual": "Manual",
    "settings.sla.dispatchAutoDesc":
      "Automatic mode: Slack/Teams webhooks are sent directly the moment an SLA is breached.",
    "settings.sla.dispatchManualDesc":
      "Manual mode: webhooks wait on the /pending-webhooks page for the operator to send them.",
    "settings.sla.switchToManual": "Switch to manual",
    "settings.sla.switchToAuto": "Switch back to automatic",
    "settings.sla.dispatchChangeFailed": "Failed to change dispatch mode.",
    "settings.sla.manualConfirmTitle": "Switch to manual mode?",
    "settings.sla.manualConfirmDesc1":
      "When this mode is active, webhooks are",
    "settings.sla.manualConfirmDescStrong": " not sent directly",
    "settings.sla.manualConfirmDesc2":
      " when an SLA is breached. They are listed on the Pending Notifications page; the operator must approve each one for dispatch.",
    "settings.sla.switchToManualConfirm": "Switch to manual mode",

    // --- ticket-routing ---
    "settings.index.ticketRouting.title": "Ticket Routing",
    "settings.index.ticketRouting.desc":
      "Category-based auto-assignment + email notification.",
    "settings.ticketRouting.title": "Ticket Routing",
    "settings.ticketRouting.subtitle":
      "Automatically opened tickets are assigned to a responsible person by category and an email notification is sent.",
    "settings.ticketRouting.loadError": "Failed to load rules.",
    "settings.ticketRouting.empty":
      "No routing rules yet. Define the first one with the form below.",
    "settings.ticketRouting.colCategory": "Category",
    "settings.ticketRouting.colEmail": "Notification email",
    "settings.ticketRouting.colAssignee": "Assigned user",
    "settings.ticketRouting.colSla": "SLA",
    "settings.ticketRouting.colActive": "Active",
    "settings.ticketRouting.noAssignee": "(no assignee)",
    "settings.ticketRouting.slaHoursValue": "{n} hours",
    "settings.ticketRouting.activeToggleAria": "Toggle rule",
    "settings.ticketRouting.ruleEnabled": "Rule enabled.",
    "settings.ticketRouting.ruleDisabled": "Rule disabled.",
    "settings.ticketRouting.ruleDeleted": "Rule disabled.",
    "settings.ticketRouting.newRule": "New rule",
    "settings.ticketRouting.categoryPlaceholder": "Select a category",
    "settings.ticketRouting.noAvailableCategories":
      "All categories already have a rule.",
    "settings.ticketRouting.emailPlaceholder": "support@company.com",
    "settings.ticketRouting.assigneeOptional": "Assigned user (optional)",
    "settings.ticketRouting.slaOptional": "SLA (hours, optional)",
    "settings.ticketRouting.categoryRequired": "Select a category.",
    "settings.ticketRouting.emailInvalid": "Enter a valid email.",
    "settings.ticketRouting.slaPositive": "SLA hours must be a positive number.",
    "settings.ticketRouting.ruleAdded": "Rule added.",
    "settings.ticketRouting.addFailed": "Failed to add rule.",
    "settings.ticketRouting.duplicateCategory":
      "A rule already exists for this category.",
    "settings.ticketRouting.outboxTitle": "Recent email notifications",
    "settings.ticketRouting.outboxError": "Failed to load notification list.",
    "settings.ticketRouting.outboxEmpty": "No email notifications yet.",
    "settings.ticketRouting.outboxDate": "Date",
    "settings.ticketRouting.outboxRecipient": "Recipient",
    "settings.ticketRouting.outboxSubject": "Subject",
    "settings.ticketRouting.outboxStatus": "Status",
    "settings.ticketRouting.eventTicketOpened": "ticket opened",
    "settings.ticketRouting.eventSlaBreach": "SLA breach",
    "settings.ticketRouting.statusPending": "Pending",
    "settings.ticketRouting.statusSent": "Sent",
    "settings.ticketRouting.statusFailed": "Failed",
    "settings.ticketRouting.smtpPendingNote":
      "Emails wait in the queue until SMTP is configured.",

    // --- taxonomies (complaint categories) ---
    "settings.taxonomies.title": "Complaint Categories",
    "settings.taxonomies.subtitle":
      "Organization-specific company-perspective taxonomy. System categories are permanent; their labels and keywords can be edited, but they are deactivated instead of deleted.",
    "settings.taxonomies.addCategory": "Add category",
    "settings.taxonomies.searchPlaceholder": "Search label or code…",
    "settings.taxonomies.showInactive": "Show inactive categories",
    "settings.taxonomies.recordCount": "{n} record(s)",
    "settings.taxonomies.loadError": "Failed to load taxonomy.",
    "settings.taxonomies.noMatch": "No matching category.",
    "settings.taxonomies.empty": "No categories.",
    "settings.taxonomies.system": "System",
    "settings.taxonomies.parentLabel": "parent:",
    "settings.taxonomies.moreKeywords": "+{n} more…",
    "settings.taxonomies.deactivate": "Deactivate",
    "settings.taxonomies.deactivated": "Category deactivated.",
    "settings.taxonomies.restore": "Restore",
    "settings.taxonomies.restored": "Category restored.",
    "settings.taxonomies.restoreFailed": "Restore failed.",
    "settings.taxonomies.createTitle": "New Category",
    "settings.taxonomies.createDesc":
      "Code is snake_case (a-z, 0-9, underscore); label in Turkish.",
    "settings.taxonomies.code": "Code",
    "settings.taxonomies.codeInvalid":
      "Code must be snake_case (lowercase + digits + underscore).",
    "settings.taxonomies.codeInUse": "This code is already in use.",
    "settings.taxonomies.label": "Label",
    "settings.taxonomies.labelPlaceholder": "e.g. Unexpected Topic",
    "settings.taxonomies.parentCategory": "Parent category (optional)",
    "settings.taxonomies.primaryCategory": "Main category (optional)",
    "settings.taxonomies.primaryCategoryHelp":
      "Which main category should this sub-category be grouped under on the dashboard? Counts always come from the review records; this mapping only drives grouping and the classifier.",
    "settings.taxonomies.none": "(none)",
    "settings.taxonomies.added": "Category added.",
    "settings.taxonomies.addFailed": "Failed to add category.",
    "settings.taxonomies.systemCategory": "(System category)",
    "settings.taxonomies.updated": "Category updated.",
    "settings.taxonomies.keywords": "Keywords",
    "settings.taxonomies.keywordTooLong":
      "A keyword cannot exceed 64 characters.",
    "settings.taxonomies.keywordMax": "At most 50 keywords.",
    "settings.taxonomies.keywordDeleteAria": "Delete {kw}",
    "settings.taxonomies.keywordPlaceholder": "word, comma-separated…",
    "settings.taxonomies.keywordHelp":
      "Add with Enter or comma; automatically lowercased. {n}/50",

    // --- taxonomies: "Suggest with AI" (WS1 onboarding) ---
    "settings.taxonomies.aiSuggest.trigger": "Suggest with AI",
    "settings.taxonomies.aiSuggest.title": "AI Category Suggestion",
    "settings.taxonomies.aiSuggest.desc":
      "Generates a tenant-specific category suggestion from your industry, company profile, and recent reviews. Nothing is applied immediately — the subset you pick is written on your confirmation.",
    "settings.taxonomies.aiSuggest.intro": "Click the button below to generate a suggestion.",
    "settings.taxonomies.aiSuggest.suggestButton": "Suggest",
    "settings.taxonomies.aiSuggest.loading": "Preparing suggestion…",
    "settings.taxonomies.aiSuggest.noCredentials":
      "No active LLM API key configured. Add one from Settings > Integrations.",
    "settings.taxonomies.aiSuggest.providerUnavailable":
      "LLM provider error, please try again.",
    "settings.taxonomies.aiSuggest.suggestFailed": "Could not generate a suggestion.",
    "settings.taxonomies.aiSuggest.addKey": "Add key",
    "settings.taxonomies.aiSuggest.empty": "No new categories found for this profile.",
    "settings.taxonomies.aiSuggest.topCategoriesTitle": "New main categories",
    "settings.taxonomies.aiSuggest.subcategoriesTitle": "Subcategories",
    "settings.taxonomies.aiSuggest.subOf": "parent: {parent}",
    "settings.taxonomies.aiSuggest.disableTitle": "Global categories suggested for disabling",
    "settings.taxonomies.aiSuggest.apply": "Apply Selected ({n})",
    "settings.taxonomies.aiSuggest.applied": "{n} item(s) applied.",
    "settings.taxonomies.aiSuggest.applyFailed": "Apply failed.",
    "settings.taxonomies.aiSuggest.parentRequired":
      "Select the '{parent}' main category for this subcategory as well.",

    // --- first analysis: category setup ---
    "settings.categorySetup.title": "Confirm your category structure",
    "settings.categorySetup.desc":
      "Your first analysis is waiting until categories that fit your organization are set.",
    "settings.categorySetup.intro":
      "Every organization's messages are different. We sampled your waiting data and suggested a category structure for your organization. Select what fits; the analysis starts with it.",
    "settings.categorySetup.loading": "Loading status…",
    "settings.categorySetup.suggesting":
      "Sampling your data and preparing category suggestions. This can take about a minute…",
    "settings.categorySetup.suggestFailedHint":
      "You can retry or continue with the default categories.",
    "settings.categorySetup.noChange":
      "The default categories look sufficient for your data; there is nothing to add.",
    "settings.categorySetup.applyAndStart": "Apply selected and start analysis ({n})",
    "settings.categorySetup.startAnalysis": "Start analysis",
    "settings.categorySetup.continueDefault": "Continue with default categories",
    "settings.categorySetup.suggestAgain": "Suggest again",
    "settings.categorySetup.retry": "Retry",
    "settings.categorySetup.editLater":
      "You can change categories later under Settings > Taxonomies.",
    "settings.categorySetup.started": "Decision saved, analysis is starting.",
    "settings.categorySetup.decideFailed": "Could not save the decision. Please try again.",
    "settings.categorySetup.waitingTitle": "First analysis is waiting for category approval",
    "settings.categorySetup.memberNotice":
      "An organization admin needs to approve the category structure before the analysis starts.",
    "settings.categorySetup.bannerAdmin":
      "{n} records are waiting to be analyzed. Review the category suggestions for your organization first.",
    "settings.categorySetup.review": "View suggestions",
    "settings.categorySetup.sample.pending":
      "The suggestion is based on {n} sample messages from your waiting data.",
    "settings.categorySetup.sample.reviews": "The suggestion is based on {n} stored reviews.",
    "settings.categorySetup.sample.none":
      "No sample messages could be read; the suggestion relies on your organization profile only.",
    "settings.categorySetup.share": "about {n}%",
    "settings.categorySetup.keptTitle": "Global categories kept",

    // --- users ---
    "settings.users.title": "Users",
    "settings.users.subtitle":
      "Users registered to the organization and pending invitations.",
    "settings.users.currentMembers": "Current members",
    "settings.users.membersError": "Failed to load member list.",
    "settings.users.noMembers": "No members yet.",
    "settings.users.emailRequired": "Email is required.",
    "settings.users.noActiveOrg": "No active organization found.",
    "settings.users.inviteCreated": "Invitation created.",
    "settings.users.inviteExists":
      "An open invitation already exists for this email.",
    "settings.users.newInvite": "Send new invitation",
    "settings.users.email": "Email",
    "settings.users.emailPlaceholder": "user@company.com",
    "settings.users.role": "Role",
    "settings.users.send": "Send",
    "settings.users.invite": "Invite",
    "settings.users.inviteLinkLabel":
      "Invitation link for {email} (one-time):",
    "settings.users.copy": "Copy",
    "settings.users.copied": "Copied.",
    "settings.users.inviteLinkHelp":
      "Share this link with the invited person now — it won't be shown again once closed.",
    "settings.users.pendingInvites": "Pending invitations",
    "settings.users.invitesError": "Failed to load invitation list.",
    "settings.users.noPending": "No pending invitations.",
    "settings.users.expiresLabel": "Expires:",
    "settings.users.revokeConfirm":
      "Are you sure you want to cancel this invitation?",
    "settings.users.revoked": "Invitation canceled.",
    "settings.users.role.admin": "Administrator",
    "settings.users.role.analyst": "Analyst",
    "settings.users.role.viewer": "Viewer",

    // --- business-dimensions ---
    "settings.dimensions.title": "Business Dimensions",
    "settings.dimensions.subtitle":
      "Break down reviews by dimensions such as segment, product, channel, and customer tier. Enable/disable each dimension independently.",
    "settings.dimensions.active": "Active",
    "settings.dimensions.displayName": "Display name",
    "settings.dimensions.csvMapping": "CSV column mapping (optional)",
    "settings.dimensions.csvPlaceholder": "e.g. customer_segment",
    "settings.dimensions.allowedValues": "Allowed values (comma-separated)",
    "settings.dimensions.allowedHelp": "If left blank, free text is accepted.",
    "settings.dimensions.saved": "Dimension saved.",
    "settings.dimensions.deleteConfirm": "Delete dimension configuration?",
    "settings.dimensions.deleted": "Deleted.",
    "settings.dimensions.default.segment": "Customer Segment",
    "settings.dimensions.default.productLine": "Product Group",
    "settings.dimensions.default.channel": "Channel",
    "settings.dimensions.default.customerTier": "Customer Tier",

    // --- 2026-08-21 — Operational Data Mappings (fact-mappings) ---
    "settings.factMappings.title": "Operational Data Mappings",
    "settings.factMappings.subtitle":
      "Map SLA, CSAT, effort, compensation, and delivery fields to your CSV upload columns. Leaving a field blank disables that operational data.",
    "settings.factMappings.saved": "Operational data mappings saved.",
    "settings.factMappings.slaResolutionStatus": "Resolution SLA Status",
    "settings.factMappings.slaFirstResponseStatus": "First Response SLA Status",
    "settings.factMappings.resolutionTime": "Resolution Time",
    "settings.factMappings.firstResponseTime": "First Response Time",
    "settings.factMappings.csat": "Survey (CSAT)",
    "settings.factMappings.agentInteractions": "Agent Interactions",
    "settings.factMappings.customerInteractions": "Customer Interactions",
    "settings.factMappings.compensationStatus": "Compensation Approval Status",
    "settings.factMappings.freightCost": "Freight Cost",
    "settings.factMappings.goodsCost": "Goods Cost",
    "settings.factMappings.refundReason": "Refund Reason",
    "settings.factMappings.deliveryStatus": "Delivery Status",
    "settings.factMappings.deliveryDetail": "Delivery Status Detail",
  },
};
