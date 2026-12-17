#if !LAB_PAD
import UIKit
import UserNotifications

@MainActor
final class FinishNotifier: NSObject, UNUserNotificationCenterDelegate {
    static let shared = FinishNotifier()
    private let center = UNUserNotificationCenter.current()
    private var posted: (at: Double, removable: Bool)?
    private var posting: Task<Void, Never>?
    private var now: Double { ProcessInfo.processInfo.systemUptime }

    func install() { center.delegate = self }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        await MainActor.run {
            PilotSession.shared.screenInUse ? [.list] : [.banner, .list, .sound]
        }
    }

    func askIfNeeded() async {
        guard UIApplication.shared.applicationState == .active,
              await center.notificationSettings().authorizationStatus == .notDetermined,
              UIApplication.shared.applicationState == .active else { return }
        let granted = try? await center.requestAuthorization(options: [.alert, .sound])
        IntentTrace.note("notice ask result=\(granted == true ? "allowed" : "denied")")
    }

    struct Settings {
        let permission: FinishNotice.Permission
        let alert: Bool
    }

    func settings() async -> Settings {
        let settings = await center.notificationSettings()
        let alert = settings.alertSetting == .enabled
        let permission: FinishNotice.Permission
        switch settings.authorizationStatus {
        case .authorized where alert: permission = .allowed
        case .notDetermined: permission = .undecided
        default: permission = .denied
        }
        return Settings(permission: permission, alert: alert)
    }

    var bannerWait: Double {
        guard let posted, !posted.removable else { return 0 }
        return FinishNotice.clearWait(postedAgo: now - posted.at, removable: false)
    }

    func clear() async -> Double {
        // A new command can arrive while the notification daemon is accepting the previous request.
        await posting?.value
        posting = nil
        center.removePendingNotificationRequests(withIdentifiers: [FinishNotice.identifier])
        center.removeDeliveredNotifications(withIdentifiers: [FinishNotice.identifier])
        return FinishNotice.clearWait(postedAgo: posted.map { now - $0.at }, removable: posted?.removable ?? true, needsTop: false)
    }

    func markBanner(removable: Bool) { posted = (now, removable) }

    func post(ok: Bool, sound: Bool, settings: Settings, reply: String?) {
        let text = FinishNotice.text(ok: ok, reply: reply)
        let content = UNMutableNotificationContent()
        content.title = text.title
        content.body = text.body
        content.threadIdentifier = FinishNotice.thread
        content.interruptionLevel = .active
        content.sound = sound ? .default : nil
        let request = UNNotificationRequest(identifier: FinishNotice.identifier, content: content, trigger: nil)
        posting = Task {
            do {
                try await center.add(request)
                markBanner(removable: true)
                trace(ok: ok, via: "notification", sound: sound, settings: settings)
            } catch {
                trace(ok: ok, via: "none", sound: false, settings: settings)
            }
        }
    }

    func postIfAllowed(ok: Bool, reply: String?) {
        Task {
            await self.postIfAllowedNow(ok: ok, reply: reply)
        }
    }

    func postIfAllowedNow(ok: Bool, reply: String?) async {
        let settings = await self.settings()
        guard settings.permission == .allowed else { return }
        self.post(ok: ok, sound: true, settings: settings, reply: reply)
        await posting?.value
    }

    func trace(ok: Bool, via: String, sound: Bool, settings: Settings) {
        IntentTrace.note("cue finish ok=\(ok ? 1 : 0) via=\(via) sound=\(sound ? 1 : 0) auth=\(settings.permission.rawValue) alert=\(settings.alert ? 1 : 0)")
    }
}
#endif
