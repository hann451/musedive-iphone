#if !LAB_PAD
import AppIntents
import Foundation
import UIKit

struct TalkToPilotIntent: AudioRecordingIntent, LiveActivityIntent {
    static let title: LocalizedStringResource = "Talk to Muse"
    static let description = IntentDescription("Talks to Muse right on the screen you are looking at. If screen sharing is off, MuseDive prepares first.")
    // Dynamic starts in the background and keeps Open When Run out of the existing shortcut.
    static let supportedModes: IntentModes = .foreground(.dynamic)

    @MainActor
    func perform() async throws -> some IntentResult {
        UserDefaults.standard.set(true, forKey: SetupProgress.Key.roundButtonUsed)
        let session = PilotSession.shared
        let talker = session.talker
        IntentTrace.note("talk \(systemContext.currentMode.debugDescription) sharing=\(session.screen.isSharing) prepared=\(session.prepared)")
        defer { talker.protectAudio() }
        // Only a click sent by this startup could itself hit the round button.
        if talker.sendingStartupInput { return .result() }
        if talker.turnUnderWay {
            talker.talk()
            return .result()
        }
        // Muse's own pointer may hit the button while it works the screen.
        if session.screenInUse {
            talker.holdLive()
            return .result()
        }
        let ready = session.canPrepareUnseen
        let route = TalkRoute.start(canControl: ready, enabled: talker.activitiesEnabled,
                                    activityActive: ready && talker.announce())
        IntentTrace.note("talk route=\(route)")
        guard route != .unavailable else { throw TalkUnavailable() }
        if route == .foreground {
            let switching = systemContext.currentMode != .foreground
            if switching {
                try await continueInForeground(alwaysConfirm: false)
            }
            try Task.checkCancellation()
            guard !talker.turnUnderWay, !session.screenInUse else { return .result() }
            // The Live Activity must be up before perform ends: otherwise protectAudio closes the floating agent's open
            // microphone, and this turn with it. It can only start once the app is in front (up to 5 s after the switch).
            for _ in 0..<25 where UIApplication.shared.applicationState != .active {
                try? await Task.sleep(for: .milliseconds(200))
            }
            _ = talker.announce()
            talker.talk(shortcut: route)
            return .result()
        }
        talker.talk(shortcut: route)
        // 20 s: the longest a press waits for listening to begin; past it the turn stops with a message instead of hanging.
        await talker.untilListening(seconds: 20)
        IntentTrace.note("talk in place listening=\(talker.state == .listening) live=\(talker.live) muse=\(session.muse.connected)")
        return .result()
    }
}

private struct TalkUnavailable: LocalizedError {
    var errorDescription: String? { String(localized: "The Live Activity cannot start. Check \(SystemPath.text(.appLiveActivities)).") }
}

struct PilotShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: TalkToPilotIntent(),
                    // The first phrase names the library shortcut made from it: SetupLabels.talkShortcutNames looks for it.
                    phrases: ["Talk to \(.applicationName)", "Ask \(.applicationName)"],
                    shortTitle: "Talk",
                    systemImageName: "mic.fill")
        AppShortcut(intent: ChatWithPilotIntent(),
                    phrases: ["Chat with \(.applicationName)", "Message \(.applicationName)"],
                    shortTitle: "Chat",
                    systemImageName: "bubble.left.fill")
    }
}
#endif
