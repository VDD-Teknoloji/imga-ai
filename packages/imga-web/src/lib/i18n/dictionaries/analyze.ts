import type { Bundle } from "./types";

/** analyze alan sözlüğü (Sprint 12 i18n): Manuel Analiz + Toplu Yükleme. */
export const analyze: Bundle = {
  tr: {
    "analyze.trendyol.title": "Trendyol'dan Çek",
    "analyze.trendyol.subtitle":
      "Mağazanızın sorularını, iade taleplerini ve ürün değerlendirmelerini toplu analize aktarın.",
    "analyze.trendyol.selectTenant": "Trendyol bağlantısını görmek için bir Kurum seçin.",
    "analyze.trendyol.connection": "Satıcı bağlantısı",
    "analyze.trendyol.seller": "Satıcı numarası",
    "analyze.trendyol.sellerWithId": "Satıcı numarası {id}",
    "analyze.trendyol.key": "API Key",
    "analyze.trendyol.secret": "API Secret",
    "analyze.trendyol.connected": "Bağlı",
    "analyze.trendyol.connectHelp":
      "Kurumunuzun Trendyol mağazasını bağlamak için satıcı bilgilerini girin.",
    "analyze.trendyol.askAdmin":
      "Mağaza henüz bağlı değil. Bağlantıyı kurması için Kurum yöneticinize başvurun.",
    "analyze.trendyol.daily": "Otomatik günlük çekim",
    "analyze.trendyol.confirmSchedule":
      "Günlük çekim ayarını kaydetmek için bu mağazanın API Key ve API Secret bilgilerini yeniden girin.",
    "analyze.trendyol.save": "Bağlantıyı kaydet",
    "analyze.trendyol.saveChange": "Değişikliği kaydet",
    "analyze.trendyol.saving": "Kaydediliyor…",
    "analyze.trendyol.cancel": "Vazgeç",
    "analyze.trendyol.remove": "Bağlantıyı kaldır",
    "analyze.trendyol.removeConfirm":
      "Bu mağazanın bağlantısı kaldırılsın mı? Günlük çekim durur. Daha önce aktarılan yorumlar korunur.",
    "analyze.trendyol.confirmRemove": "Kaldır",
    "analyze.trendyol.fetchTitle": "Soruları ve iadeleri çek",
    "analyze.trendyol.fetchHelp":
      "Yeni kayıtlar toplu analize gönderilir. Bu çekimde otomatik Ticket açılmaz.",
    "analyze.trendyol.kinds": "Çekilecek kayıtlar",
    "analyze.trendyol.questions": "Ürün soruları",
    "analyze.trendyol.claims": "İade talepleri",
    "analyze.trendyol.period": "Dönem",
    "analyze.trendyol.days": "Son {n} gün",
    "analyze.trendyol.start": "Çekimi başlat",
    "analyze.trendyol.starting": "Başlatılıyor…",
    "analyze.trendyol.fileTitle": "Ürün değerlendirmelerini yükle",
    "analyze.trendyol.fileLabel": "Değerlendirme dosyası",
    "analyze.trendyol.fileHelp":
      "Trendyol Satıcı Paneli’nde Değerlendirmeler ekranını açın. Dışa aktardığınız CSV veya XLSX dosyasını seçin (en fazla 5 MiB).",
    "analyze.trendyol.noReviewsApi":
      "Trendyol ürün yorumları için bir API ucu sunmadığından bu yorumlar dosyadan alınır.",
    "analyze.trendyol.upload": "Dosyayı yükle",
    "analyze.trendyol.uploading": "Yükleniyor…",
    "analyze.trendyol.progress": "Çekim durumu",
    "analyze.trendyol.loading": "Yükleniyor…",
    "analyze.trendyol.retry": "Tekrar dene",
    "analyze.trendyol.notFound": "Bu çalıştırma bulunamadı.",
    "analyze.trendyol.pollError": "Durum bilgisi alınamadı. Birazdan yeniden denenecek.",
    "analyze.trendyol.newCount": "Yeni kayıt",
    "analyze.trendyol.skippedCount": "Önceden aktarılmış",
    "analyze.trendyol.partial": "Verilerin bir kısmı alınabildi. Alınan kayıtlar işlendi.",
    "analyze.trendyol.partial.questions": "Ürün sorularının tamamı alınamadı.",
    "analyze.trendyol.partial.claims": "İade taleplerinin tamamı alınamadı.",
    "analyze.trendyol.truncated":
      "Çekim kayıt sınırına ulaştı. Seçilen dönemdeki bazı kayıtlar bu çekimin dışında kaldı.",
    "analyze.trendyol.delivered": "Yeni kayıtlar toplu analize gönderildi.",
    "analyze.trendyol.continue": "Toplu yüklemeye git",
    "analyze.trendyol.newImport": "Yeni çekim",
    "analyze.trendyol.runs": "Son çalıştırmalar",
    "analyze.trendyol.noRuns": "Henüz bir çekim yapılmadı.",
    "analyze.trendyol.runCount": "{n} yeni kayıt",
    "analyze.trendyol.trigger.manual": "Elle çekim",
    "analyze.trendyol.trigger.schedule": "Günlük çekim",
    "analyze.trendyol.status.queued": "Sırada",
    "analyze.trendyol.status.fetching": "Veriler alınıyor",
    "analyze.trendyol.status.delivering": "Toplu analize gönderiliyor",
    "analyze.trendyol.status.done": "Tamamlandı",
    "analyze.trendyol.status.empty": "Yeni kayıt yok",
    "analyze.trendyol.status.failed": "Çekim başarısız",
    "analyze.trendyol.error.trendyol_auth_failed":
      "Trendyol kimlik bilgilerini doğrulayamadı. Satıcı numarasını, API Key ve API Secret bilgilerini kontrol edin.",
    "analyze.trendyol.error.trendyol_forbidden":
      "Trendyol erişime izin vermedi. Satıcı hesabının entegrasyon yetkilerini kontrol edin.",
    "analyze.trendyol.error.trendyol_rate_limited":
      "Trendyol istek sınırına ulaşıldı. Bir süre bekleyip yeniden deneyin.",
    "analyze.trendyol.error.trendyol_unavailable":
      "Trendyol şu anda yanıt vermiyor. Daha sonra yeniden deneyin.",
    "analyze.trendyol.error.trendyol_bad_file":
      "Dosya okunamadı. Satıcı Paneli’nden dışa aktarılan, boş olmayan ve en fazla 5 MiB boyutunda bir CSV veya XLSX dosyası seçin.",
    "analyze.trendyol.error.no_new_records":
      "Seçilen kayıtlarda analize eklenecek yeni bir kayıt bulunamadı.",
    "analyze.trendyol.error.invalid_request": "İstek geçersiz. Girdiğiniz bilgileri kontrol edin.",
    "analyze.trendyol.error.connection_not_found":
      "Satıcı bağlantısı bulunamadı. Bağlantı durumunu kontrol edin.",
    "analyze.trendyol.error.run_not_found": "Bu çalıştırma bulunamadı.",
    "analyze.trendyol.error.sync_busy":
      "Bu mağaza için bir çekim sürüyor. Son çalıştırmalardan ilerlemeyi izleyebilirsiniz.",
    "analyze.trendyol.error.connection_removed": "Mağaza bağlantısı kaldırıldığı için çekim durdu.",
    "analyze.trendyol.error.credential_changed":
      "Mağazanın bağlantı bilgileri değiştiği için çekim durdu. Güncel bilgilerle yeni bir çekim başlatın.",
    "analyze.trendyol.error.sync_failed":
      "Veriler işlenirken çekim başarısız oldu. Yeniden deneyin.",
    "analyze.trendyol.error.batch_missing": "Bu çekime ait toplu analiz işi bulunamadı.",
    "analyze.trendyol.error.batch_not_completed":
      "Bu çekime ait toplu analiz tamamlanamadı. Ayrıntıları toplu yükleme geçmişinden kontrol edin.",
    "analyze.trendyol.error.unknown": "İşlem tamamlanamadı. Lütfen yeniden deneyin.",
    // --- Manuel Analiz (analyze/page.tsx) ---
    "analyze.manual.title": "Yorum Analiz Et",
    "analyze.manual.subtitle":
      "Müşteri yorumunu yapıştırın. Duygu ve kategori analizi yapılır; kurum otomasyon ayarına göre gerekirse Ticket otomatik açılır.",
    "analyze.manual.textLabel": "Yorum metni",
    "analyze.manual.textPlaceholder":
      "Örnek: Kargom 5 gündür gelmedi, takip numarası da çalışmıyor.",
    "analyze.manual.charCount": "{count} / {max} karakter",
    "analyze.manual.npsLabel": "NPS (opsiyonel, 0–10)",
    "analyze.manual.analyzing": "Analiz ediliyor...",
    "analyze.manual.submit": "Analiz Et",
    "analyze.manual.newAnalysis": "Yeni analiz",
    "analyze.manual.npsRange": "NPS 0 ile 10 arasında olmalı.",
    "analyze.manual.textTooLong": "Metin 10.000 karakteri aşıyor.",
    "analyze.manual.noPermission": "Bu işlem için yetkin yok.",
    "analyze.manual.analyzeFailed": "Analiz tamamlanamadı.",
    "analyze.manual.triggeredLayers": "Tetiklenen Katmanlar",
    "analyze.manual.hideDetails": "Detayları Gizle",
    "analyze.manual.showDetails": "Detayları Göster",
    "analyze.manual.resultTitle": "Analiz sonucu",
    "analyze.manual.sentiment": "Duygu",
    "analyze.manual.category": "Kategori",
    "analyze.manual.confidenceSuffix": "%{pct} güven",
    "analyze.manual.companyPerspective": "Şirket perspektifi",
    "analyze.manual.noMatch": "eşleşme yok",
    "analyze.manual.summary": "Özet",
    "analyze.manual.promoteSuccess": "Manuel olarak Ticket açıldı.",
    "analyze.manual.alreadyLinked": "Bu analiz zaten bir Ticket'a bağlı.",
    "analyze.manual.categoryNotConfigured":
      "Kategori bu kurumda yapılandırılmamış — Ticket açılamadı.",
    "analyze.manual.promoteFailed": "Ticket açılamadı.",
    "analyze.manual.goNewTicket": "Yeni Ticket'a git",
    "analyze.manual.goExistingTicket": "Mevcut Ticket'a git",
    "analyze.manual.ticketIdLabel": "Ticket ID:",
    "analyze.manual.promoteAnyway": "Yine de Ticket Aç",
    "analyze.manual.promoteHint": "Sistem güvenini geçersiz kıl — manuel olarak Ticket aç.",
    "analyze.manual.decision.create.title": "Otomatik Ticket açıldı",
    "analyze.manual.decision.create.message":
      "Kurumunuzun otomasyon ayarı bu yoruma göre yeni bir Ticket açtı.",
    "analyze.manual.decision.dedup.title": "Aynı metin son 24 saatte zaten analiz edildi",
    "analyze.manual.decision.dedup.message":
      "Tekrar Ticket açılmadı; mevcut Ticket'ın altında çalışmaya devam et.",
    "analyze.manual.decision.mode.title": "Otomasyon modu manuel — Ticket açılmadı",
    "analyze.manual.decision.mode.message":
      "Manuel modda yalnızca duygu ve kategori analizi yapılır; Ticket açma için kurum ayarlarını Tam veya Yarı otomatik yap.",
    "analyze.manual.decision.threshold.title": "Eşik altı — Ticket açılmadı",
    "analyze.manual.decision.threshold.message":
      "Kurum otomasyon eşiği bu yorumu otomatik Ticket açmak için yeterli bulmadı; metni manuel inceleyebilirsin.",
    "analyze.manual.decision.belirsiz.title": "Otomatik Ticket açılmadı",
    "analyze.manual.decision.belirsiz.message":
      "Diğer ve Belirsiz kategorilerindeki yorumlar için otomatik Ticket açılmaz.",
    "analyze.manual.decision.quality.title": "Analiz dışında tutuldu",
    "analyze.manual.decision.quality.message":
      "Bu kayıt için Ticket açılmadı. Çalışan geri bildirimleri ayrı saklanır ve müşteri analizine katılmaz.",

    // --- Toplu Yükleme (analyze/upload/page.tsx) ---
    "analyze.upload.backManual": "Manuel Analiz",
    "analyze.upload.title": "Toplu Yükleme",
    "analyze.upload.subtitle":
      "CSV ya da XLSX yükleyin; metinler arka planda analiz edilir, sonuç Analiz Arşivi'nde görünür.",
    "analyze.upload.step.file": "Dosya",
    "analyze.upload.step.columns": "Sütunlar",
    "analyze.upload.step.progress": "İlerleme",
    "analyze.upload.step.categories": "Kategoriler",
    "analyze.upload.step3CategoriesTitle": "Adım 3 — Kategoriler",
    "analyze.upload.step.done": "Tamamlandı",
    "analyze.upload.reconnected":
      "Devam eden yükleme bulundu ({file}) — ilerlemeye yeniden bağlanıldı.",
    "analyze.upload.previewFailedDetail": "Önizleme alınamadı: {detail}",
    "analyze.upload.previewFailed": "Önizleme alınamadı.",
    "analyze.upload.uploadError": "Yükleme sırasında hata oluştu.",
    "analyze.upload.resultUnavailable": "Bu yüklemenin sonucu alınamadı.",
    "analyze.upload.cancelFailed": "İptal başarısız.",
    "analyze.upload.template.heading": "İlk defa mı yüklüyorsunuz? Önce şablonu indirin.",
    "analyze.upload.template.bodyBefore": "Yorumlarınızı şablondaki ",
    "analyze.upload.template.bodyAfter":
      " kolonuna yapıştırın. Şablona uymayan dosyalar reddedilir.",
    "analyze.upload.template.dateHint":
      "Dosyadaki tarih kolonu yorumun kendi tarihi olarak kullanılır — " +
      "analizler ve trendler bu tarihe göre gruplanır. Boşsa yükleme " +
      "zamanı kullanılır. Biçim: YYYY-AA-GG veya gg.aa.yyyy.",
    "analyze.upload.template.downloadFailedRetry":
      "Şablon indirilemedi. Lütfen daha sonra tekrar deneyin.",
    "analyze.upload.template.downloadFailed": "Şablon indirilemedi.",
    "analyze.upload.template.download": "Şablonu İndir",
    "analyze.upload.step1Title": "Adım 1 — Dosya Seç",
    "analyze.upload.onlyCsvXlsx": "Sadece .csv veya .xlsx dosyaları kabul edilir.",
    "analyze.upload.fileTooLarge": "Dosya 50 MB sınırını aşıyor.",
    "analyze.upload.dropzone": "Dosyayı buraya bırakın veya tıklayarak seçin",
    "analyze.upload.dropzoneHint": "CSV, XLSX — en fazla 50 MB, en fazla 25.000 satır",
    "analyze.upload.step2Title": "Adım 2 — Sütun Eşleştirme",
    "analyze.upload.rowCount": "{n} satır",
    "analyze.upload.analyzingColumns": "Sütunlar analiz ediliyor…",
    "analyze.upload.noAutoDetect":
      "Otomatik tespit alınamadı; yorum sütunu yükleme sırasında sunucu tarafından belirlenecek.",
    "analyze.upload.autoCreateTitle": "Otomatik Ticket aç",
    "analyze.upload.autoCreateHelp":
      "Kurumunuzun otomasyon modu ayarına göre eşiği geçen satırlar için otomatik Ticket açılır. Kapalıysa hiçbir satır Ticket açmaz; tüm analizler Analiz Arşivi'nde listelenir.",
    "analyze.upload.back": "Geri",
    "analyze.upload.fixErrorsTitle": "Dosyadaki engelleyici hataları düzeltip yeniden yükleyin",
    "analyze.upload.piiConsentFirst": "Önce PII onayı verin",
    "analyze.upload.uploading": "Yükleniyor…",
    "analyze.upload.startUpload": "Yüklemeyi Başlat",
    "analyze.upload.loadingJob": "Yükleme bilgisi yükleniyor…",
    "analyze.upload.step3Title": "Adım 3 — İlerleme",
    "analyze.upload.stat.processed": "İşlenen",
    "analyze.upload.stat.succeeded": "Başarılı",
    "analyze.upload.stat.failed": "Hatalı",
    "analyze.upload.stat.duplicates": "Tekrar",
    "analyze.upload.stat.tickets": "Ticket",
    "analyze.upload.estimatedTime": "Kalan tahmini süre: ~{n} dakika",
    "analyze.upload.cancel": "İptal Et",
    "analyze.upload.step4Prefix": "Adım 4 — ",
    "analyze.upload.errorSummary": "Hata özeti ({n})",
    "analyze.upload.rowPrefix": "Satır {n}:",
    "analyze.upload.general": "Genel:",
    "analyze.upload.viewAnalyses": "Bu Yüklemenin Analizlerini Gör",
    "analyze.upload.openReviewList": "Yorum listesini aç",
    "analyze.upload.newUpload": "Yeni Yükleme",
    "analyze.upload.validation.cannotUpload": "Bu dosya yüklenemez",
    "analyze.upload.validation.okBefore": "Dosya şablona uygun — ",
    "analyze.upload.validation.okAfter": " satır analiz edilecek.",
    "analyze.upload.validation.warnSummary":
      "{valid} satır analiz edilecek · {warn} satır atlanacak",
    "analyze.upload.validation.warnFooter":
      "Bu satırları yine de yükleyebilirsiniz; atlanan satırlar analiz edilmez.",
    "analyze.upload.status.completed": "Tamamlandı",
    "analyze.upload.status.failed": "Başarısız",
    "analyze.upload.status.cancelled": "İptal edildi",
    "analyze.upload.status.processing": "İşleniyor",
    "analyze.upload.status.queued": "Sıraya alındı",

    // --- 2026-08-18 (Dalga 3, WS2): Adım 4 Veri Kalitesi kartı ---
    "analyze.upload.quality.title": "Veri Kalitesi",
    "analyze.upload.quality.validCount": "{n} temiz satır",
    "analyze.upload.quality.duplicate": "Tekrar",
    "analyze.upload.quality.empty": "Boş",
    "analyze.upload.quality.informational": "Bilgilendirme",
    "analyze.upload.quality.meaningless": "Anlamsız",

    // --- Twitter'dan Çek (analyze/twitter/page.tsx) ---
    "analyze.twitter.back": "Toplu Yükleme",
    "analyze.twitter.title": "Twitter'dan Çek",
    "analyze.twitter.journeyHelp": "Adımı her gönderinin metnine göre belirleriz.",
    "analyze.manual.journey": "Yolculuk aşaması",
    "analyze.manual.journeyNone": "Belirlenemedi",
    "analyze.twitter.subtitle":
      "X/Twitter'da markanız hakkında yazılan Türkçe gönderileri çekin; metinler toplu yükleme ile aynı boru hattında analiz edilir.",
    "analyze.twitter.formTitle": "Arama",
    "analyze.twitter.brandLabel": "Marka / şirket adı",
    "analyze.twitter.brandPlaceholder": "Örn. Karaca",
    "analyze.twitter.brandHelp":
      "AI bu addan ve kurum profilinizden (sektör, iş tanımı) arama terimlerini çıkarır; aynı adı taşıyan kişi, yer ve şarkıları hariç tutar.",
    "analyze.twitter.planButton": "AI ile anahtar kelimeleri çıkar",
    "analyze.twitter.planning": "Anahtar kelimeler çıkarılıyor…",
    "analyze.twitter.planDone":
      "Anahtar kelimeler çıkarıldı — listeyi kontrol edip düzenleyebilirsiniz.",
    "analyze.twitter.planFailed": "Anahtar kelimeler çıkarılamadı, lütfen tekrar deneyin.",
    "analyze.twitter.planNoKeys":
      "Aktif LLM anahtarı yok — Ayarlar > Entegrasyonlar'dan ekleyin ya da terimleri elle yazın.",
    "analyze.twitter.planBrandRequired": "Önce marka adını yazın.",
    "analyze.twitter.summaryLabel": "AI marka özeti",
    "analyze.twitter.includeLabel": "Dahil edilen terimler",
    "analyze.twitter.excludeTermsLabel": "Hariç tutulanlar",
    "analyze.twitter.ambiguousNote":
      "Marka adı tek başına belirsiz (yaygın soyadı/kelime); AI terimleri ürün ve hesap birleşimleriyle kurdu.",
    "analyze.twitter.queryPreview": "X sorgusu",
    "analyze.twitter.termLabel": "Arama terimleri",
    "analyze.twitter.termPlaceholder": "Örn. karaca tencere, @karacaonline, -cem karaca",
    "analyze.twitter.termHelp":
      "Gönderi metinlerinde aranır. Virgülle birden çok terim yazabilirsiniz; başına - koyduklarınız hariç tutulur. AI planı bu alanı doldurur, dilediğiniz gibi düzenleyin.",
    "analyze.twitter.relevanceLabel": "AI alaka kontrolü",
    "analyze.twitter.relevanceHelp":
      'Çekilen her gönderi "bu marka hakkında mı?" diye AI\'a sorulur; alakasızlar arşive girmeden elenir. Yaygın soyadı/kelime olan markalar için önerilir.',
    "analyze.twitter.countLabel": "Kaç gönderi çekilsin?",
    "analyze.twitter.countOption": "{n} gönderi",
    "analyze.twitter.periodLabel": "Arama dönemi",
    "analyze.twitter.period.7": "Son 7 gün",
    "analyze.twitter.period.30": "Son 30 gün",
    "analyze.twitter.period.90": "Son 90 gün",
    "analyze.twitter.period.365": "Son 1 yıl",
    "analyze.twitter.costGuard":
      "En fazla {limit} gönderi okunur. Toplam ücret en çok {cost} USD olur.",
    "analyze.twitter.authorCostHelp":
      "X, yazar bilgileri için ayrıca ücret alabilir. Bu ücret tahmine dahildir.",
    "analyze.twitter.dailyRemaining": "Bugün Kurum için X’ten {remaining} gönderi daha okunabilir.",
    "analyze.twitter.dailyInsufficient":
      "Kurumun bugünkü kotasından {remaining} gönderi kaldı. X her arama için en az {minimum} gönderilik kota gerektirir.",
    "analyze.twitter.fetchActive":
      "Bu Kurum için bir X içe aktarma işlemi zaten sırada veya devam ediyor.",
    "analyze.twitter.dailyLimitReached": "Kurumun günlük X okuma sınırına ulaşıldı.",
    "analyze.twitter.dailyLimitReset":
      "Kurumun günlük X kotası yeni bir okuma için yetersiz. {time} sonrasında tekrar deneyin.",
    "analyze.twitter.budgetUnavailable":
      "Kurumun günlük X okuma kotası doğrulanamadı. Lütfen daha sonra tekrar deneyin.",
    "analyze.twitter.accessDenied":
      "X uygulamasının bu arama uç noktasına erişim izni yok. Sistem yöneticinize başvurun.",
    "analyze.twitter.configFailed": "X okuma ücreti alınamadı.",
    "analyze.twitter.tokenRejected":
      "X erişim anahtarını reddetti. Sistem yöneticinizden anahtarı yenilemesini isteyin.",
    "analyze.twitter.creditsExhausted":
      "X API kredisi tükendi veya harcama sınırına ulaşıldı. Sistem yöneticinize başvurun.",
    "analyze.twitter.queryTooLong":
      "X sorgusu çok uzun. Terim sayısını azaltın. Son 7 gün için sınır 512 karakter, diğer dönemler için 1.024 karakter.",
    "analyze.twitter.rateLimited": "X istek sınırına ulaşıldı. {time} sonrasında tekrar deneyin.",
    "analyze.twitter.rateLimitedFallback":
      "X istek sınırına ulaşıldı. 15 dakika sonra tekrar deneyin.",
    "analyze.twitter.unavailable": "X API şu anda yanıt vermiyor. Daha sonra tekrar deneyin.",
    "analyze.twitter.noneAccepted": "Bu aramada içe aktarılacak yeni gönderi bulunamadı.",
    "analyze.twitter.summary":
      "X'ten {fetched} gönderi okundu · {dropped} elendi{reasons} · {accepted} kaydedildi",
    "analyze.twitter.queryInfo":
      "{provider} / {endpoint} · Arama başlangıcı {start} · Hedef {requested} · Okuma sınırı {limit} · {pages} sayfa",
    "analyze.twitter.estimatedCost": "Yaklaşık {cost} USD",
    "analyze.twitter.limitReached": "Hedefe ulaşmadan {n} gönderilik okuma sınırına gelindi.",
    "analyze.twitter.drop.already_imported": "zaten kayıtlı {n}",
    "analyze.twitter.drop.duplicate": "aynı gönderi {n}",
    "analyze.twitter.drop.retweet": "yeniden paylaşım {n}",
    "analyze.twitter.drop.too_short": "çok kısa {n}",
    "analyze.twitter.drop.relevance": "alaka dışı {n}",
    "analyze.twitter.drop.language": "dil {n}",
    "analyze.twitter.drop.collab": "işbirliği veya reklam {n}",
    "analyze.twitter.drop.ai": "AI alaka kontrolü {n}",
    "analyze.twitter.drop.over_target": "hedefi aşan {n}",
    "analyze.twitter.drop.invalid": "geçersiz {n}",
    "analyze.twitter.excludeLabel": "Hariç tutulacak hesap (opsiyonel)",
    "analyze.twitter.excludePlaceholder": "resmi hesabınız",
    "analyze.twitter.excludeHelp":
      "Resmi hesabınızın kendi paylaşımları müşteri sesi değildir; kullanıcı adını yazarsanız elenir. Bu hesaba yazılan yanıtlar ise korunur.",
    "analyze.twitter.infoTitle": "Nasıl çalışır?",
    "analyze.twitter.info":
      "Seçilen dönemdeki en yeni Türkçe gönderilerden arama terimini içerenler veya resmi hesaba yazılanlar alınır. Yeniden paylaşımlar ve daha önce kaydedilen gönderiler elenir. Gönderi bağlantısı ve yazarın X kullanıcı adı arşivde yorumla birlikte saklanır.",
    "analyze.twitter.durationHint":
      "Çekim, istenen sayıya ve AI kontrolüne göre 30 saniye – birkaç dakika sürebilir.",
    "analyze.twitter.submit": "Çek ve Analiz Et",
    "analyze.twitter.submitting": "Gönderiler çekiliyor…",
    "analyze.twitter.queued": "{found} gönderi bulundu — analiz kuyruğa alındı.",
    "analyze.twitter.filteredNote": " {n} alakasız gönderi elendi.",
    "analyze.twitter.aiFilteredNote": " AI alaka kontrolü {n} gönderiyi eledi.",
    "analyze.twitter.aiSkippedNote":
      " (AI alaka kontrolü çalışmadı — LLM anahtarı yok ya da hata.)",
    "analyze.twitter.queuedPartial":
      "{found} gönderi bulundu (X'te bu arama için daha fazla Türkçe sonuç yok) — analiz kuyruğa alındı.",
    "analyze.twitter.notConfigured":
      "X entegrasyonu için IMGA_X_API_BEARER_TOKEN tanımlanmamış. Sistem yöneticinize başvurun.",
    "analyze.twitter.failed": "Gönderiler çekilemedi, lütfen tekrar deneyin.",
    "analyze.twitter.termRequired": "Arama terimi en az 2 karakter olmalı.",

    // --- Arka plan ilerleme kartı (twitter-fetch-progress.tsx) ---
    "analyze.twitter.progressTitle": "Gönderiler çekiliyor",
    "analyze.twitter.progressQueued": "Kuyrukta bekleniyor…",
    "analyze.twitter.progressStageFetching": "X/Twitter taranıyor…",
    "analyze.twitter.progressStageJudging": "AI alaka kontrolü çalışıyor…",
    "analyze.twitter.progressStageFinalizing": "Analiz kuyruğa hazırlanıyor…",
    "analyze.twitter.progressFound": "{n} gönderi bulundu",
    "analyze.twitter.progressJudging": "{n} gönderi AI kontrolünde",
    "analyze.twitter.progressPages": "{n} sayfa tarandı",
    "analyze.twitter.progressOldest": "En eskisi: {date}",
    "analyze.twitter.progressExcludedCollab": "{n} işbirliği/reklam gönderisi hariç tutuldu",
    "analyze.twitter.progressElapsed": "{time} geçti",
    "analyze.twitter.progressLeaveHint": "Sayfadan ayrılabilirsiniz, çekim arka planda sürer.",
    "analyze.twitter.continueToUpload": "Toplu Yükleme'ye devam et",
    "analyze.twitter.noResultsError":
      '"{term}" için uygun gönderi bulunamadı: X\'ten {fetched} gönderi çekildi, {filteredOut} tanesi alaka filtresinde elendi. Terimleri değiştirip tekrar deneyin.',
    "analyze.twitter.noRelevantError":
      "{found} gönderi çekildi ama AI alaka kontrolü hiçbirini markayla ilişkilendiremedi. Terimleri daraltın ya da AI kontrolünü kapatıp tekrar deneyin.",
    "analyze.twitter.jobLost":
      "İlerleme takibi kesildi. İşlem arka planda sürüyor olabilir — birkaç dakika sonra Toplu Yükleme listesini kontrol edin.",

    // --- Geçmiş Yüklemeler (analyze/upload/history/page.tsx) ---
    "analyze.history.backUpload": "Toplu Yükleme",
    "analyze.history.title": "Geçmiş Yüklemeler",
    "analyze.history.newUpload": "Yeni Yükleme",
    "analyze.history.loading": "Yükleniyor…",
    "analyze.history.emptyBefore": "Henüz toplu yükleme yok. İlk dosyanızı ",
    "analyze.history.emptyLink": "buradan",
    "analyze.history.emptyAfter": " yükleyebilirsiniz.",
    "analyze.history.retry": "Tekrar Dene",
    "analyze.history.retryQueued": "Yükleme kuyruğa alındı — kaldığı satırdan devam edecek.",
    "analyze.history.retryFailed": "Tekrar deneme başarısız.",
    "analyze.history.retryConnector":
      "Bu analiz bir veri bağlantısından geldi ve elle yeniden denenemez. Eksik kalan kayıtlar bir sonraki çekimde yeniden alınır.",
    "analyze.history.col.date": "Tarih",
    "analyze.history.col.file": "Dosya",
    "analyze.history.col.rows": "Satır",
    "analyze.history.col.status": "Durum",
    "analyze.history.col.succeeded": "Başarılı",
    "analyze.history.col.failed": "Hata",
    "analyze.history.col.tickets": "Ticket",
    "analyze.history.viewAnalyses": "Analizleri gör →",
    "analyze.history.loadMore": "Daha fazla göster",
    "analyze.history.status.queued": "Sırada",
    "analyze.history.status.processing": "İşleniyor",
    "analyze.history.status.completed": "Tamamlandı",
    "analyze.history.status.failed": "Başarısız",
    "analyze.history.status.cancelled": "İptal",

    // --- 2026-08-18 (Dalga 3, WS2): Kalite Raporu paneli ---
    "analyze.history.qualityReport.action": "Kalite Raporu",
    "analyze.history.qualityReport.title": "Veri Kalitesi Raporu",
    "analyze.history.qualityReport.subtitle":
      "Bu yüklemenin bayrak sayaçları, en çok tekrarlanan metinler ve çalışan bazlı kırılım.",
    "analyze.history.qualityReport.duplicate": "Tekrar",
    "analyze.history.qualityReport.empty": "Boş",
    "analyze.history.qualityReport.offTopic": "Konu dışı",
    "analyze.history.qualityReport.informational": "Bilgilendirme",
    "analyze.history.qualityReport.meaningless": "Anlamsız",
    "analyze.history.qualityReport.topRepeatedTitle": "En Çok Tekrarlanan Metinler",
    "analyze.history.qualityReport.byEmployeeTitle": "Çalışan Bazlı Kırılım",
    "analyze.history.qualityReport.col.text": "Metin",
    "analyze.history.qualityReport.col.count": "Adet",
    "analyze.history.qualityReport.col.employee": "Çalışan",
    "analyze.history.qualityReport.col.total": "Toplam",
    "analyze.history.qualityReport.unknownEmployee": "Bilinmiyor",
    "analyze.history.qualityReport.aiAssessmentTitle": "Yapay Zekâ Değerlendirmesi",
    "analyze.history.qualityReport.notGeneratedYet":
      "Bu yükleme için henüz bir değerlendirme üretilmedi.",
    "analyze.history.qualityReport.notGeneratedYetViewer":
      "Bu yükleme için henüz bir değerlendirme üretilmedi.",
    "analyze.history.qualityReport.generateButton": "Değerlendirme Üret",
    "analyze.history.qualityReport.generating": "Değerlendirme üretiliyor…",
    "analyze.history.qualityReport.generatedMeta": "{model} · {date}",
    "analyze.history.qualityReport.generateFailed": "Değerlendirme üretilemedi.",
    "analyze.history.qualityReport.loadFailed": "Kalite raporu yüklenemedi.",
    "analyze.history.qualityReport.close": "Kapat",

    // --- Yeniden analiz (yalnız kurum yöneticisi) ---
    "analyze.history.reanalyze.action": "Yeniden Analiz Et",
    "analyze.history.reanalyze.confirmTitle": "Yeniden analiz edilsin mi?",
    "analyze.history.reanalyze.confirmDesc":
      "Bu yüklemenin {count} yorumu yeni sınıflandırma kurallarıyla yeniden analiz edilecek; insan düzeltmeleri korunur. Sürebilir.",
    "analyze.history.reanalyze.confirm": "Yeniden analiz et",
    "analyze.history.reanalyze.cancel": "Vazgeç",
    "analyze.history.reanalyze.submitting": "Kuyruğa alınıyor…",
    "analyze.history.reanalyze.queued": "Yeniden analiz kuyruğa alındı",
    "analyze.history.reanalyze.failed": "Yeniden analiz başlatılamadı.",
    "analyze.history.reanalyze.noPermission":
      "Yeniden analiz için kurum yöneticisi olmanız gerekir.",
    "analyze.history.reanalyze.allButton": "Tüm yorumları yeniden analiz et",
    "analyze.history.reanalyze.allConfirmTitle": "Kurumun tüm yorumları yeniden analiz edilsin mi?",
    "analyze.history.reanalyze.allConfirmDesc":
      "Kurumdaki TÜM yorumlar yeni sınıflandırma kurallarıyla baştan analiz edilecek; insan düzeltmeleri korunur. Veri hacmine göre uzun sürebilir ve bu süre boyunca analiz sonuçları değişmeye devam eder. Tek bir yüklemeyi güncellemek istiyorsanız satır bazındaki Yeniden Analiz Et'i kullanın.",
    "analyze.history.reanalyze.allConfirm": "Evet, tümünü yeniden analiz et",

    // --- Sütun eşleme (components/analyze/column-mapping-preview.tsx) ---
    "analyze.mapping.hint":
      'Sütun açıklamasına tıklayarak elle değiştirebilirsiniz. "Yoksay" seçilen sütunlar yüklemeye dahil edilmez.',
    "analyze.mapping.manuallyChanged": "elle değiştirildi",
    "analyze.mapping.autoDetectedInline": "(otomatik tespit)",
    "analyze.mapping.sampleLabel": "Örnek: ",
    "analyze.mapping.alternativeLabel": "Alternatif tespit: ",
    "analyze.mapping.noRows": "Önizleme için satır yok.",

    // --- Güven rozeti (components/analyze/confidence-badge.tsx) ---
    "analyze.confidence.high": "Yüksek güven",
    "analyze.confidence.medium": "Orta güven",
    "analyze.confidence.low": "Düşük güven — lütfen kontrol edin",

    // --- PII uyarısı (components/analyze/pii-warning-banner.tsx) ---
    "analyze.pii.heading": "Bu dosyada kişisel veri içerebilecek sütun(lar) bulundu.",
    "analyze.pii.detectedColumns": "Tespit edilen sütun(lar): ",
    "analyze.pii.body":
      "Bu sütunlardaki değerler analiz sürecinde işlenecek ve ilgili kurumun veri kayıtlarında saklanabilir. KVKK uyarınca yüklemeye devam etmek için aşağıdaki onayı işaretleyin.",
    "analyze.pii.consent": "Bu kolonlardaki kişisel verilerin işlenmesine onay veriyorum.",
  },
  en: {
    "analyze.trendyol.title": "Import from Trendyol",
    "analyze.trendyol.subtitle":
      "Send your store’s questions, return claims and product reviews to batch analysis.",
    "analyze.trendyol.selectTenant": "Select an organization to view its Trendyol connection.",
    "analyze.trendyol.connection": "Seller connection",
    "analyze.trendyol.seller": "Seller ID",
    "analyze.trendyol.sellerWithId": "Seller ID {id}",
    "analyze.trendyol.key": "API Key",
    "analyze.trendyol.secret": "API Secret",
    "analyze.trendyol.connected": "Connected",
    "analyze.trendyol.connectHelp":
      "Enter the seller credentials to connect your organization’s Trendyol store.",
    "analyze.trendyol.askAdmin":
      "No store is connected yet. Ask your organization administrator to connect one.",
    "analyze.trendyol.daily": "Automatic daily import",
    "analyze.trendyol.confirmSchedule":
      "Enter this store’s API Key and API Secret again to save the daily import setting.",
    "analyze.trendyol.save": "Save connection",
    "analyze.trendyol.saveChange": "Save change",
    "analyze.trendyol.saving": "Saving…",
    "analyze.trendyol.cancel": "Cancel",
    "analyze.trendyol.remove": "Remove connection",
    "analyze.trendyol.removeConfirm":
      "Remove this store’s connection? Daily imports will stop. Previously imported reviews will remain available.",
    "analyze.trendyol.confirmRemove": "Remove",
    "analyze.trendyol.fetchTitle": "Import questions and return claims",
    "analyze.trendyol.fetchHelp":
      "New records go to batch analysis. This import does not open Tickets automatically.",
    "analyze.trendyol.kinds": "Records to import",
    "analyze.trendyol.questions": "Product questions",
    "analyze.trendyol.claims": "Return claims",
    "analyze.trendyol.period": "Period",
    "analyze.trendyol.days": "Last {n} days",
    "analyze.trendyol.start": "Start import",
    "analyze.trendyol.starting": "Starting…",
    "analyze.trendyol.fileTitle": "Upload product reviews",
    "analyze.trendyol.fileLabel": "Review file",
    "analyze.trendyol.fileHelp":
      "Open Reviews in the Trendyol Seller Panel. Select the CSV or XLSX file you exported (up to 5 MiB).",
    "analyze.trendyol.noReviewsApi":
      "Trendyol does not offer an API endpoint for product reviews, so these reviews are imported from a file.",
    "analyze.trendyol.upload": "Upload file",
    "analyze.trendyol.uploading": "Uploading…",
    "analyze.trendyol.progress": "Import progress",
    "analyze.trendyol.loading": "Loading…",
    "analyze.trendyol.retry": "Try again",
    "analyze.trendyol.notFound": "This run could not be found.",
    "analyze.trendyol.pollError": "Could not get the latest status. Trying again shortly.",
    "analyze.trendyol.newCount": "New records",
    "analyze.trendyol.skippedCount": "Previously imported",
    "analyze.trendyol.partial":
      "Only part of the data could be retrieved. The available records were processed.",
    "analyze.trendyol.partial.questions": "Some product questions could not be retrieved.",
    "analyze.trendyol.partial.claims": "Some return claims could not be retrieved.",
    "analyze.trendyol.truncated":
      "The import reached its record limit. Some records from the selected period were left out.",
    "analyze.trendyol.delivered": "New records were sent to batch analysis.",
    "analyze.trendyol.continue": "Go to batch upload",
    "analyze.trendyol.newImport": "New import",
    "analyze.trendyol.runs": "Recent runs",
    "analyze.trendyol.noRuns": "No imports have run yet.",
    "analyze.trendyol.runCount": "{n} new records",
    "analyze.trendyol.trigger.manual": "Manual import",
    "analyze.trendyol.trigger.schedule": "Scheduled import",
    "analyze.trendyol.status.queued": "Queued",
    "analyze.trendyol.status.fetching": "Fetching records",
    "analyze.trendyol.status.delivering": "Sending to batch analysis",
    "analyze.trendyol.status.done": "Completed",
    "analyze.trendyol.status.empty": "No new records",
    "analyze.trendyol.status.failed": "Import failed",
    "analyze.trendyol.error.trendyol_auth_failed":
      "Trendyol could not verify the credentials. Check the seller ID, API Key and API Secret.",
    "analyze.trendyol.error.trendyol_forbidden":
      "Trendyol denied access. Check the seller account’s integration permissions.",
    "analyze.trendyol.error.trendyol_rate_limited":
      "Trendyol’s request limit was reached. Wait a while and try again.",
    "analyze.trendyol.error.trendyol_unavailable":
      "Trendyol is not responding. Please try again later.",
    "analyze.trendyol.error.trendyol_bad_file":
      "The file could not be read. Select a non-empty CSV or XLSX export from the Seller Panel, up to 5 MiB.",
    "analyze.trendyol.error.no_new_records": "No new records were found to add to the analysis.",
    "analyze.trendyol.error.invalid_request": "Invalid request. Check the details you entered.",
    "analyze.trendyol.error.connection_not_found":
      "Seller connection not found. Check the connection status.",
    "analyze.trendyol.error.run_not_found": "This run could not be found.",
    "analyze.trendyol.error.sync_busy":
      "An import is in progress for this store. Select it in Recent runs to see its progress.",
    "analyze.trendyol.error.connection_removed":
      "The import stopped because the store connection was removed.",
    "analyze.trendyol.error.credential_changed":
      "The import stopped because the store credentials changed. Start a new import with the current credentials.",
    "analyze.trendyol.error.sync_failed":
      "The import failed while processing the data. Please try again.",
    "analyze.trendyol.error.batch_missing":
      "The batch analysis job for this import could not be found.",
    "analyze.trendyol.error.batch_not_completed":
      "Batch analysis for this import did not finish. Check the batch upload history for details.",
    "analyze.trendyol.error.unknown": "The request could not be completed. Please try again.",
    // --- Manual Analysis (analyze/page.tsx) ---
    "analyze.manual.title": "Analyze Comment",
    "analyze.manual.subtitle":
      "Paste a customer comment. Sentiment and category analysis runs; depending on your organization's automation setting, a Ticket may be opened automatically.",
    "analyze.manual.textLabel": "Comment text",
    "analyze.manual.textPlaceholder":
      "Example: My package hasn't arrived for 5 days, and the tracking number doesn't work either.",
    "analyze.manual.charCount": "{count} / {max} characters",
    "analyze.manual.npsLabel": "NPS (optional, 0–10)",
    "analyze.manual.analyzing": "Analyzing...",
    "analyze.manual.submit": "Analyze",
    "analyze.manual.newAnalysis": "New analysis",
    "analyze.manual.npsRange": "NPS must be between 0 and 10.",
    "analyze.manual.textTooLong": "Text exceeds 10,000 characters.",
    "analyze.manual.noPermission": "You don't have permission for this action.",
    "analyze.manual.analyzeFailed": "Analysis could not be completed.",
    "analyze.manual.triggeredLayers": "Triggered Layers",
    "analyze.manual.hideDetails": "Hide Details",
    "analyze.manual.showDetails": "Show Details",
    "analyze.manual.resultTitle": "Analysis result",
    "analyze.manual.sentiment": "Sentiment",
    "analyze.manual.category": "Category",
    "analyze.manual.confidenceSuffix": "{pct}% confidence",
    "analyze.manual.companyPerspective": "Company perspective",
    "analyze.manual.noMatch": "no match",
    "analyze.manual.summary": "Summary",
    "analyze.manual.promoteSuccess": "Ticket opened manually.",
    "analyze.manual.alreadyLinked": "This analysis is already linked to a Ticket.",
    "analyze.manual.categoryNotConfigured":
      "Category is not configured for this organization — could not open a Ticket.",
    "analyze.manual.promoteFailed": "Ticket could not be opened.",
    "analyze.manual.goNewTicket": "Go to new Ticket",
    "analyze.manual.goExistingTicket": "Go to existing Ticket",
    "analyze.manual.ticketIdLabel": "Ticket ID:",
    "analyze.manual.promoteAnyway": "Open Ticket Anyway",
    "analyze.manual.promoteHint": "Override the system's confidence — open a Ticket manually.",
    "analyze.manual.decision.create.title": "Ticket opened automatically",
    "analyze.manual.decision.create.message":
      "Your organization's automation setting opened a new Ticket for this comment.",
    "analyze.manual.decision.dedup.title":
      "The same text was already analyzed in the last 24 hours",
    "analyze.manual.decision.dedup.message":
      "No new Ticket was opened; continue working under the existing Ticket.",
    "analyze.manual.decision.mode.title": "Automation mode is manual — no Ticket opened",
    "analyze.manual.decision.mode.message":
      "In manual mode only sentiment and category analysis runs; to open Tickets, set your organization to Full or Semi-automatic.",
    "analyze.manual.decision.threshold.title": "Below threshold — no Ticket opened",
    "analyze.manual.decision.threshold.message":
      "The organization's automation threshold didn't find this comment sufficient to open a Ticket automatically; you can review the text manually.",
    "analyze.manual.decision.belirsiz.title": "No automatic Ticket opened",
    "analyze.manual.decision.belirsiz.message":
      "Reviews in Other and Unclear do not automatically open Tickets.",
    "analyze.manual.decision.quality.title": "Excluded from analysis",
    "analyze.manual.decision.quality.message":
      "No Ticket was opened for this record. Employee feedback is stored separately and excluded from customer analysis.",

    // --- Bulk Upload (analyze/upload/page.tsx) ---
    "analyze.upload.backManual": "Manual Analysis",
    "analyze.upload.title": "Bulk Upload",
    "analyze.upload.subtitle":
      "Upload a CSV or XLSX; texts are analyzed in the background and results appear in the Analysis Archive.",
    "analyze.upload.step.file": "File",
    "analyze.upload.step.columns": "Columns",
    "analyze.upload.step.progress": "Progress",
    "analyze.upload.step.categories": "Categories",
    "analyze.upload.step3CategoriesTitle": "Step 3 — Categories",
    "analyze.upload.step.done": "Completed",
    "analyze.upload.reconnected":
      "Found an in-progress upload ({file}) — reconnected to its progress.",
    "analyze.upload.previewFailedDetail": "Preview failed: {detail}",
    "analyze.upload.previewFailed": "Preview failed.",
    "analyze.upload.uploadError": "An error occurred during upload.",
    "analyze.upload.resultUnavailable": "Could not load the result of this upload.",
    "analyze.upload.cancelFailed": "Cancellation failed.",
    "analyze.upload.template.heading": "First time uploading? Download the template first.",
    "analyze.upload.template.bodyBefore": "Paste your comments into the ",
    "analyze.upload.template.bodyAfter":
      " column of the template. Files that don't match the template are rejected.",
    "analyze.upload.template.dateHint":
      "The date column in your file is used as the review's own date — " +
      "analyses and trends are grouped by it. Left empty, the upload " +
      "time is used. Format: YYYY-MM-DD or dd.mm.yyyy.",
    "analyze.upload.template.downloadFailedRetry":
      "Template could not be downloaded. Please try again later.",
    "analyze.upload.template.downloadFailed": "Template could not be downloaded.",
    "analyze.upload.template.download": "Download Template",
    "analyze.upload.step1Title": "Step 1 — Select File",
    "analyze.upload.onlyCsvXlsx": "Only .csv or .xlsx files are accepted.",
    "analyze.upload.fileTooLarge": "File exceeds the 50 MB limit.",
    "analyze.upload.dropzone": "Drop the file here or click to select",
    "analyze.upload.dropzoneHint": "CSV, XLSX — up to 50 MB, up to 25,000 rows",
    "analyze.upload.step2Title": "Step 2 — Column Mapping",
    "analyze.upload.rowCount": "{n} rows",
    "analyze.upload.analyzingColumns": "Analyzing columns…",
    "analyze.upload.noAutoDetect":
      "Automatic detection unavailable; the review column will be resolved server-side during upload.",
    "analyze.upload.autoCreateTitle": "Open Tickets automatically",
    "analyze.upload.autoCreateHelp":
      "Depending on your organization's automation mode, Tickets are opened automatically for rows that pass the threshold. If off, no row opens a Ticket; all analyses are listed in the Analysis Archive.",
    "analyze.upload.back": "Back",
    "analyze.upload.fixErrorsTitle": "Fix the blocking errors in the file and re-upload",
    "analyze.upload.piiConsentFirst": "Give PII consent first",
    "analyze.upload.uploading": "Uploading…",
    "analyze.upload.startUpload": "Start Upload",
    "analyze.upload.loadingJob": "Loading upload info…",
    "analyze.upload.step3Title": "Step 3 — Progress",
    "analyze.upload.stat.processed": "Processed",
    "analyze.upload.stat.succeeded": "Succeeded",
    "analyze.upload.stat.failed": "Failed",
    "analyze.upload.stat.duplicates": "Duplicates",
    "analyze.upload.stat.tickets": "Ticket",
    "analyze.upload.estimatedTime": "Estimated time left: ~{n} minutes",
    "analyze.upload.cancel": "Cancel",
    "analyze.upload.step4Prefix": "Step 4 — ",
    "analyze.upload.errorSummary": "Error summary ({n})",
    "analyze.upload.rowPrefix": "Row {n}:",
    "analyze.upload.general": "General:",
    "analyze.upload.viewAnalyses": "View This Upload's Analyses",
    "analyze.upload.openReviewList": "Open the review list",
    "analyze.upload.newUpload": "New Upload",
    "analyze.upload.validation.cannotUpload": "This file can't be uploaded",
    "analyze.upload.validation.okBefore": "File matches the template — ",
    "analyze.upload.validation.okAfter": " rows will be analyzed.",
    "analyze.upload.validation.warnSummary":
      "{valid} rows will be analyzed · {warn} rows will be skipped",
    "analyze.upload.validation.warnFooter":
      "You can still upload these; skipped rows won't be analyzed.",
    "analyze.upload.status.completed": "Completed",
    "analyze.upload.status.failed": "Failed",
    "analyze.upload.status.cancelled": "Cancelled",
    "analyze.upload.status.processing": "Processing",
    "analyze.upload.status.queued": "Queued",

    // --- 2026-08-18 (Wave 3, WS2): Step 4 Data Quality card ---
    "analyze.upload.quality.title": "Data Quality",
    "analyze.upload.quality.validCount": "{n} clean rows",
    "analyze.upload.quality.duplicate": "Duplicate",
    "analyze.upload.quality.empty": "Empty",
    "analyze.upload.quality.informational": "Informational",
    "analyze.upload.quality.meaningless": "Meaningless",

    // --- Import from Twitter (analyze/twitter/page.tsx) ---
    "analyze.twitter.back": "Bulk Upload",
    "analyze.twitter.title": "Import from Twitter",
    "analyze.twitter.journeyHelp": "We determine the stage from the text of each post.",
    "analyze.manual.journey": "Journey stage",
    "analyze.manual.journeyNone": "Not determined",
    "analyze.twitter.subtitle":
      "Pull Turkish posts about your brand from X/Twitter; the texts run through the same pipeline as bulk uploads.",
    "analyze.twitter.formTitle": "Search",
    "analyze.twitter.brandLabel": "Brand / company name",
    "analyze.twitter.brandPlaceholder": "e.g. Karaca",
    "analyze.twitter.brandHelp":
      "The AI derives search terms from this name and your company profile (industry, description) and excludes namesake people, places and songs.",
    "analyze.twitter.planButton": "Extract keywords with AI",
    "analyze.twitter.planning": "Extracting keywords…",
    "analyze.twitter.planDone": "Keywords extracted — review and edit the list as needed.",
    "analyze.twitter.planFailed": "Could not extract keywords, please try again.",
    "analyze.twitter.planNoKeys":
      "No active LLM key — add one under Settings > Integrations or type the terms manually.",
    "analyze.twitter.planBrandRequired": "Enter the brand name first.",
    "analyze.twitter.summaryLabel": "AI brand summary",
    "analyze.twitter.includeLabel": "Included terms",
    "analyze.twitter.excludeTermsLabel": "Excluded",
    "analyze.twitter.ambiguousNote":
      "The bare brand name is ambiguous (a common surname/word); the AI built the terms from product and account combinations.",
    "analyze.twitter.queryPreview": "X query",
    "analyze.twitter.termLabel": "Search terms",
    "analyze.twitter.termPlaceholder": "e.g. karaca tencere, @karacaonline, -cem karaca",
    "analyze.twitter.termHelp":
      "Matched inside post texts. Separate several terms with commas; a leading - excludes a term. The AI plan fills this field — edit it freely.",
    "analyze.twitter.relevanceLabel": "AI relevance check",
    "analyze.twitter.relevanceHelp":
      'Every fetched post is asked "is this about the brand?"; unrelated ones are dropped before they reach the archive. Recommended for brands that are common surnames/words.',
    "analyze.twitter.countLabel": "How many posts?",
    "analyze.twitter.countOption": "{n} posts",
    "analyze.twitter.periodLabel": "Search period",
    "analyze.twitter.period.7": "Last 7 days",
    "analyze.twitter.period.30": "Last 30 days",
    "analyze.twitter.period.90": "Last 90 days",
    "analyze.twitter.period.365": "Last year",
    "analyze.twitter.costGuard":
      "Up to {limit} posts will be read. The total cost is at most {cost} USD.",
    "analyze.twitter.authorCostHelp":
      "X may charge separately for author information. This estimate includes that charge.",
    "analyze.twitter.dailyRemaining": "Your organization can read {remaining} more X posts today.",
    "analyze.twitter.dailyInsufficient":
      "Your organization has {remaining} reads left today. X requires at least {minimum} reads for each search.",
    "analyze.twitter.fetchActive":
      "An X import is already queued or running for your organization.",
    "analyze.twitter.dailyLimitReached": "Your organization has reached its daily X read limit.",
    "analyze.twitter.dailyLimitReset":
      "Your organization has too few X reads left for another import. Try again after {time}.",
    "analyze.twitter.budgetUnavailable":
      "Could not verify your organization’s daily X read allowance. Please try again later.",
    "analyze.twitter.accessDenied":
      "The X application does not have access to this search endpoint. Contact your administrator.",
    "analyze.twitter.configFailed": "Could not load X read prices.",
    "analyze.twitter.tokenRejected":
      "X rejected the access token. Ask your administrator to renew it.",
    "analyze.twitter.creditsExhausted":
      "The X API has run out of credits or reached its spending limit. Contact your administrator.",
    "analyze.twitter.queryTooLong":
      "The X query is too long. Use fewer terms. The limit is 512 characters for the last 7 days and 1,024 for longer periods.",
    "analyze.twitter.rateLimited": "X has reached its request limit. Try again after {time}.",
    "analyze.twitter.rateLimitedFallback":
      "X has reached its request limit. Try again in 15 minutes.",
    "analyze.twitter.unavailable": "The X API is currently unavailable. Try again later.",
    "analyze.twitter.noneAccepted": "No new posts from this search qualified for import.",
    "analyze.twitter.summary":
      "{fetched} posts read from X · {dropped} excluded{reasons} · {accepted} saved",
    "analyze.twitter.queryInfo":
      "{provider} / {endpoint} · Search from {start} · Target {requested} · Read limit {limit} · {pages} pages",
    "analyze.twitter.estimatedCost": "About {cost} USD",
    "analyze.twitter.limitReached": "The read limit of {n} posts was reached before the target.",
    "analyze.twitter.drop.already_imported": "already imported {n}",
    "analyze.twitter.drop.duplicate": "duplicate post {n}",
    "analyze.twitter.drop.retweet": "repost {n}",
    "analyze.twitter.drop.too_short": "too short {n}",
    "analyze.twitter.drop.relevance": "irrelevant {n}",
    "analyze.twitter.drop.language": "language {n}",
    "analyze.twitter.drop.collab": "sponsored {n}",
    "analyze.twitter.drop.ai": "AI relevance check {n}",
    "analyze.twitter.drop.over_target": "over target {n}",
    "analyze.twitter.drop.invalid": "invalid {n}",
    "analyze.twitter.excludeLabel": "Account to exclude (optional)",
    "analyze.twitter.excludePlaceholder": "your official handle",
    "analyze.twitter.excludeHelp":
      "Your official account's own posts aren't customer voice; enter the handle to filter them out. Replies addressed to that account are kept.",
    "analyze.twitter.infoTitle": "How it works:",
    "analyze.twitter.info":
      "The import reads the latest Turkish posts in the selected period that mention the search term or address the official account. Reposts and previously imported posts are excluded. The archive stores the post link and the author’s X handle with each review.",
    "analyze.twitter.durationHint":
      "Fetching takes 30 seconds to a few minutes depending on the requested count and the AI check.",
    "analyze.twitter.submit": "Fetch & Analyze",
    "analyze.twitter.submitting": "Fetching posts…",
    "analyze.twitter.queued": "{found} posts found — analysis queued.",
    "analyze.twitter.filteredNote": " {n} unrelated posts were dropped.",
    "analyze.twitter.aiFilteredNote": " The AI relevance check dropped {n} posts.",
    "analyze.twitter.aiSkippedNote": " (AI relevance check did not run — no LLM key or an error.)",
    "analyze.twitter.queuedPartial":
      "{found} posts found (no more Turkish results on X for this search) — analysis queued.",
    "analyze.twitter.notConfigured":
      "IMGA_X_API_BEARER_TOKEN is missing from the X integration. Contact your administrator.",
    "analyze.twitter.failed": "Could not fetch posts, please try again.",
    "analyze.twitter.termRequired": "The search term must be at least 2 characters.",

    // --- Background progress card (twitter-fetch-progress.tsx) ---
    "analyze.twitter.progressTitle": "Fetching posts",
    "analyze.twitter.progressQueued": "Waiting in queue…",
    "analyze.twitter.progressStageFetching": "Scanning X/Twitter…",
    "analyze.twitter.progressStageJudging": "Running AI relevance check…",
    "analyze.twitter.progressStageFinalizing": "Preparing for analysis…",
    "analyze.twitter.progressFound": "{n} posts found",
    "analyze.twitter.progressJudging": "{n} posts under AI review",
    "analyze.twitter.progressPages": "{n} pages scanned",
    "analyze.twitter.progressOldest": "Oldest: {date}",
    "analyze.twitter.progressExcludedCollab": "{n} sponsored/collab posts excluded",
    "analyze.twitter.progressElapsed": "{time} elapsed",
    "analyze.twitter.progressLeaveHint":
      "You can leave this page — the import keeps running in the background.",
    "analyze.twitter.continueToUpload": "Continue to Bulk Upload",
    "analyze.twitter.noResultsError":
      'No suitable posts found for "{term}": {fetched} posts fetched from X, {filteredOut} dropped by the relevance filter. Try different terms.',
    "analyze.twitter.noRelevantError":
      "{found} posts fetched, but the AI relevance check couldn't connect any of them to the brand. Narrow the terms or turn off the AI check and try again.",
    "analyze.twitter.jobLost":
      "Progress tracking was lost. The import may still be running in the background — check the Bulk Upload list in a few minutes.",

    // --- Past Uploads (analyze/upload/history/page.tsx) ---
    "analyze.history.backUpload": "Bulk Upload",
    "analyze.history.title": "Past Uploads",
    "analyze.history.newUpload": "New Upload",
    "analyze.history.loading": "Loading…",
    "analyze.history.emptyBefore": "No bulk uploads yet. You can upload your first file ",
    "analyze.history.emptyLink": "here",
    "analyze.history.emptyAfter": ".",
    "analyze.history.retry": "Retry",
    "analyze.history.retryQueued": "Upload queued — it will resume from where it left off.",
    "analyze.history.retryFailed": "Retry failed.",
    "analyze.history.retryConnector":
      "This analysis came from a data connection and cannot be retried manually. Missing records are fetched again on the next import.",
    "analyze.history.col.date": "Date",
    "analyze.history.col.file": "File",
    "analyze.history.col.rows": "Rows",
    "analyze.history.col.status": "Status",
    "analyze.history.col.succeeded": "Succeeded",
    "analyze.history.col.failed": "Errors",
    "analyze.history.col.tickets": "Ticket",
    "analyze.history.viewAnalyses": "View analyses →",
    "analyze.history.loadMore": "Show more",
    "analyze.history.status.queued": "Queued",
    "analyze.history.status.processing": "Processing",
    "analyze.history.status.completed": "Completed",
    "analyze.history.status.failed": "Failed",
    "analyze.history.status.cancelled": "Cancelled",

    // --- 2026-08-18 (Wave 3, WS2): Quality Report panel ---
    "analyze.history.qualityReport.action": "Quality Report",
    "analyze.history.qualityReport.title": "Data Quality Report",
    "analyze.history.qualityReport.subtitle":
      "This upload's flag counts, most repeated texts, and per-employee breakdown.",
    "analyze.history.qualityReport.duplicate": "Duplicate",
    "analyze.history.qualityReport.empty": "Empty",
    "analyze.history.qualityReport.offTopic": "Off topic",
    "analyze.history.qualityReport.informational": "Informational",
    "analyze.history.qualityReport.meaningless": "Meaningless",
    "analyze.history.qualityReport.topRepeatedTitle": "Most Repeated Texts",
    "analyze.history.qualityReport.byEmployeeTitle": "Per-Employee Breakdown",
    "analyze.history.qualityReport.col.text": "Text",
    "analyze.history.qualityReport.col.count": "Count",
    "analyze.history.qualityReport.col.employee": "Employee",
    "analyze.history.qualityReport.col.total": "Total",
    "analyze.history.qualityReport.unknownEmployee": "Unknown",
    "analyze.history.qualityReport.aiAssessmentTitle": "AI Assessment",
    "analyze.history.qualityReport.notGeneratedYet":
      "No assessment has been generated for this upload yet.",
    "analyze.history.qualityReport.notGeneratedYetViewer":
      "No assessment has been generated for this upload yet.",
    "analyze.history.qualityReport.generateButton": "Generate Assessment",
    "analyze.history.qualityReport.generating": "Generating assessment…",
    "analyze.history.qualityReport.generatedMeta": "{model} · {date}",
    "analyze.history.qualityReport.generateFailed": "Could not generate the assessment.",
    "analyze.history.qualityReport.loadFailed": "Could not load the quality report.",
    "analyze.history.qualityReport.close": "Close",

    // --- Re-analysis (tenant admin only) ---
    "analyze.history.reanalyze.action": "Re-analyze",
    "analyze.history.reanalyze.confirmTitle": "Re-analyze this upload?",
    "analyze.history.reanalyze.confirmDesc":
      "The {count} reviews in this upload will be re-analyzed with the new classification rules; human corrections are preserved. This may take a while.",
    "analyze.history.reanalyze.confirm": "Re-analyze",
    "analyze.history.reanalyze.cancel": "Cancel",
    "analyze.history.reanalyze.submitting": "Queueing…",
    "analyze.history.reanalyze.queued": "Re-analysis queued",
    "analyze.history.reanalyze.failed": "Could not start the re-analysis.",
    "analyze.history.reanalyze.noPermission": "Re-analysis requires a tenant admin role.",
    "analyze.history.reanalyze.allButton": "Re-analyze all reviews",
    "analyze.history.reanalyze.allConfirmTitle": "Re-analyze every review in this tenant?",
    "analyze.history.reanalyze.allConfirmDesc":
      "EVERY review in this tenant will be re-analyzed from scratch with the new classification rules; human corrections are preserved. Depending on your data volume this can take a long time, and analysis results will keep changing until it finishes. To update a single upload, use the per-row Re-analyze action instead.",
    "analyze.history.reanalyze.allConfirm": "Yes, re-analyze everything",

    // --- Column mapping (components/analyze/column-mapping-preview.tsx) ---
    "analyze.mapping.hint":
      'Click a column\'s description to change it manually. Columns set to "Ignore" are excluded from the upload.',
    "analyze.mapping.manuallyChanged": "manually changed",
    "analyze.mapping.autoDetectedInline": "(auto-detected)",
    "analyze.mapping.sampleLabel": "Sample: ",
    "analyze.mapping.alternativeLabel": "Alternative detection: ",
    "analyze.mapping.noRows": "No rows to preview.",

    // --- Confidence badge (components/analyze/confidence-badge.tsx) ---
    "analyze.confidence.high": "High confidence",
    "analyze.confidence.medium": "Medium confidence",
    "analyze.confidence.low": "Low confidence — please check",

    // --- PII warning (components/analyze/pii-warning-banner.tsx) ---
    "analyze.pii.heading": "This file contains column(s) that may include personal data.",
    "analyze.pii.detectedColumns": "Detected column(s): ",
    "analyze.pii.body":
      "Values in these columns will be processed during analysis and may be stored in the organization's data records. Under KVKK (data protection law), check the consent below to continue with the upload.",
    "analyze.pii.consent": "I consent to the processing of the personal data in these columns.",
  },
};
