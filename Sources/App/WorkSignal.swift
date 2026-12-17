#if !LAB_PAD
import AudioToolbox
import UIKit

@MainActor
final class WorkSignal {
    // Separate system sounds for transcript, first action and the two outcomes, leaving recording tones distinct.
    private enum Tone {
        static let heard: SystemSoundID = 1057
        static let began: SystemSoundID = 1104
        static let success: SystemSoundID = 1054
        static let failure: SystemSoundID = 1053
    }

    private unowned let session: PilotSession
    private let notifier = FinishNotifier.shared
    private var pendingResult: Bool?
    private var cue = WorkCue()
    private var commandsAtWork = 0
    private var settling: Task<Void, Never>?
    private var monitor: Task<Void, Never>?
    private var now: Double { ProcessInfo.processInfo.systemUptime }
    var resultID: Double? { cue.resultUntil }
    var finishReply: String? { cue.finishReply }
    var overlay: WorkCue.Overlay? { cue.overlay(at: now) }

    init(session: PilotSession) {
        self.session = session
    }

    private func refreshDisplay() {
        session.objectWillChange.send()
        guard let until = cue.resultUntil else { return }
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(max(0, until - ProcessInfo.processInfo.systemUptime)), tolerance: .zero)
            self?.session.objectWillChange.send()
        }
    }

    func heard() { play(Tone.heard) }

    private func play(_ sound: SystemSoundID) {
        guard WorkCue.maySound(during: session.talker.state) else { return }
        AudioServicesPlaySystemSound(sound)
    }

    func begin(canPaint: Bool, needsTop: Bool) async {
        commandsAtWork += 1
        let foreground = UIApplication.shared.applicationState == .active
        let toastWait = self.toastWait
        if cue.begin(at: now) == .began {
            session.objectWillChange.send()
            monitor?.cancel()
            pendingResult = nil
            let app = foreground ? "active" : "background"
            IntentTrace.note("cue began phase=\(session.talker.state.rawValue) app=\(app) hold=\(TalkAudio.holdOpen ? 1 : 0)")
            play(Tone.began)
            let paint = canPaint && session.bubble.floating
            if paint { session.bubble.paintWorkingFrame() }
            // All concurrent commands must join this wait before reading the screen.
            settling = Task {
                let wait = max(await notifier.clear(), toastWait, paint ? 0.3 : 0)
                if wait > 0 { try? await Task.sleep(for: .seconds(wait)) }
            }
        }
        await settling?.value
        settling = nil
        // Each invocation has its own target, even when several share the same toast dismissal.
        if needsTop, notifier.bannerWait > 0 {
            try? await Task.sleep(for: .seconds(notifier.bannerWait))
        }
    }

    func end(ok: Bool) {
        commandsAtWork -= 1
        cue.end(at: now, ok: ok)
        IntentTrace.note("cue end ok=\(ok ? 1 : 0) atWork=\(commandsAtWork)")
        guard commandsAtWork == 0 else { return }
        monitor?.cancel()
        monitor = Task { [weak self] in
            // Quarter-second checks keep the cue prompt even when the PiP frame timer is off.
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(250))
                guard !Task.isCancelled, let self else { return }
                if case let .finished(ok) = self.cue.check(at: self.now, commandsAtWork: self.commandsAtWork,
                                                          phase: self.session.talker.state) {
                    self.finished(ok: ok)
                    await self.finish(ok: ok)
                    return
                }
            }
        }
    }

    func invoked() { cue.invoked() }

    /// A job is under way (or about to be read out as finished): a result shown earlier in the turn is out of date.
    var working: Bool { overlay == .working }
    /// True while a finished job's banner is already scheduled via the monitor task.
    var finishingWork: Bool { pendingResult != nil }

    func replied(_ text: String) {
        cue.replied(at: now, text: text)
        IntentTrace.note("cue reply")
    }

    private func finished(ok: Bool) {
        refreshDisplay()
        pendingResult = ok
        IntentTrace.note("cue result ok=\(ok ? 1 : 0) message=\(cue.finishReply == nil ? 0 : 1)")
    }

    private var toastWait: Double {
        FinishNotice.toastWait(foreground: UIApplication.shared.applicationState == .active, resultUntil: cue.resultUntil,
                               now: now)
    }

    /// For a command that reads the screen without being a phone job (camera.capture). screenInUse is already true:
    /// the redraw takes the toast down.
    func clearToast() async {
        let wait = toastWait
        guard wait > 0 else { return }
        session.objectWillChange.send()
        try? await Task.sleep(for: .seconds(wait))
    }

    func endTurn() -> Bool {
        if case let .finished(ok) = cue.turnEnded(at: now, commandsAtWork: commandsAtWork) {
            finished(ok: ok)
        }
        // The monitor may still be fetching notification settings.
        guard let ok = pendingResult else { return false }
        monitor?.cancel()
        let talker = session.talker
        guard FinishNotice.alertsAtTurnEnd(foreground: UIApplication.shared.applicationState == .active,
                                           activity: talker.live, speaking: talker.speaking, screenBusy: screenBusy) else {
            monitor = Task { await finish(ok: ok) }
            return false
        }
        pendingResult = nil
        let sound = WorkCue.maySound(during: talker.state)
        alert(ok: ok, ending: true, sound: sound)
        Task {
            notifier.trace(ok: ok, via: "activity", sound: sound, settings: await notifier.settings())
        }
        return true
    }

    private func alert(ok: Bool, ending: Bool, sound: Bool) {
        session.talker.activity.result(ok: ok, sound: sound, ending: ending, reply: cue.finishReply)
        notifier.markBanner(removable: false)
    }

    var screenBusy: Bool { session.screenInUse || session.talker.automaticStartup }

    private func finish(ok: Bool) async {
        let settings = await notifier.settings()
        let talker = session.talker
        guard !Task.isCancelled else { return }
        pendingResult = nil
        let spoke = talker.speaking
        defer { if spoke { Task { await self.cueAfterSpeech(ok: ok) } } }
        switch FinishNotice.channel(activity: talker.live, permission: settings.permission,
                                    phase: talker.state, speaking: talker.speaking, screenBusy: screenBusy,
                                    foreground: UIApplication.shared.applicationState == .active) {
        case .inApp(let sound):
            UINotificationFeedbackGenerator().notificationOccurred(ok ? .success : .error)
            if sound { play(ok ? Tone.success : Tone.failure) }
            if !spoke { announce(ok: ok) }
            notifier.trace(ok: ok, via: "app", sound: sound, settings: settings)
        case .activityAlert(let sound):
            alert(ok: ok, ending: false, sound: sound)
            notifier.trace(ok: ok, via: "activity", sound: sound, settings: settings)
        case .notification(let sound):
            notifier.post(ok: ok, sound: sound, settings: settings, reply: cue.finishReply)
        case .tone:
            play(ok ? Tone.success : Tone.failure)
            notifier.trace(ok: ok, via: "tone", sound: true, settings: settings)
        case .none:
            notifier.trace(ok: ok, via: "none", sound: false, settings: settings)
        }
    }

    /// The result went up silently while Muse was reading its reply: its tone (and VoiceOver's word) follow the
    /// speech, unless the next job or instruction has begun.
    private func cueAfterSpeech(ok: Bool) async {
        // Later than 15 s the sound is too far removed from the action.
        let deadline = now + 15
        let talker = session.talker
        while talker.speaking, now < deadline {
            try? await Task.sleep(for: .milliseconds(250))
        }
        guard !talker.speaking, !working, cue.resultUntil != nil, WorkCue.maySound(during: talker.state), !screenBusy else { return }
        play(ok ? Tone.success : Tone.failure)
        announce(ok: ok)
    }

    private func announce(ok: Bool) {
        guard UIAccessibility.isVoiceOverRunning else { return }
        UIAccessibility.post(notification: .announcement, argument: AgentFace.resultCaption(ok: ok))
    }
}
#endif
