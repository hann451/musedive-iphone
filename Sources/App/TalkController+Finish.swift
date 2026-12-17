#if !LAB_PAD
import Foundation
import UIKit

extension TalkController {
    func finishActivity(signal: WorkSignal, failure: String?, stopped: Bool) {
        if TalkAudio.holdOpen {
            if let failure { activity.report(String(localized: "Could not do it"), failure) }
            activity.show(.idle)
            return
        }
        TalkAudio.release()
        // A failed or stopped turn says so first; the work result then comes by notification or tone.
        if failure == nil, !stopped, signal.endTurn() || (!signal.working && activity.endWithRecentResult()) { return }
        if let failure { activity.report(String(localized: "Could not do it"), failure) }
        activity.end(failure != nil ? String(localized: "Could not do it") : stopped ? String(localized: "Conversation stopped")
                     : reply.isEmpty ? String(localized: "Ended") : String(localized: "Answered"),
                     line: failure ?? "")
    }

    func finishTextActivity(signal: WorkSignal, failure: String?, stopped: Bool,
                            noReply: Bool = false, workNotified: Bool = false) {
        let inBackground = UIApplication.shared.applicationState != .active
        if TalkAudio.holdOpen {
            if let failure {
                if activity.active {
                    activity.report(String(localized: "Could not do it"), failure)
                } else if inBackground {
                    FinishNotifier.shared.postIfAllowed(ok: false, reply: failure)
                }
                activity.show(.idle)
                return
            }
            if !stopped, !reply.isEmpty, !signal.working, !signal.finishingWork, signal.overlay == nil, inBackground {
                if activity.active {
                    activity.show(.idle)
                    activity.result(ok: true, sound: true, ending: false, reply: reply)
                } else {
                    FinishNotifier.shared.postIfAllowed(ok: true, reply: reply)
                }
                return
            }
            if !stopped, noReply, reply.isEmpty, !activity.active, inBackground,
               !signal.working, !signal.finishingWork, signal.overlay == nil, !workNotified, !signal.screenBusy {
                FinishNotifier.shared.postIfAllowed(ok: false, reply: status)
            }
            activity.show(.idle)
            return
        }
        if failure == nil, !stopped, signal.endTurn() || (!signal.working && activity.endWithRecentResult()) { return }
        if let failure {
            if activity.active {
                activity.report(String(localized: "Could not do it"), failure)
                activity.end(String(localized: "Could not do it"), line: failure)
            } else if inBackground {
                FinishNotifier.shared.postIfAllowed(ok: false, reply: failure)
            }
            return
        }
        if !stopped, !reply.isEmpty, !signal.working, !signal.finishingWork, signal.overlay == nil, inBackground {
            if activity.active {
                activity.result(ok: true, sound: true, ending: true, reply: reply)
            } else {
                FinishNotifier.shared.postIfAllowed(ok: true, reply: reply)
            }
            return
        }
        if !stopped, noReply, reply.isEmpty, !activity.active, inBackground,
           !signal.working, !signal.finishingWork, signal.overlay == nil, !workNotified, !signal.screenBusy {
            FinishNotifier.shared.postIfAllowed(ok: false, reply: status)
        }
        activity.end(stopped ? String(localized: "Conversation stopped")
                     : reply.isEmpty ? String(localized: "Ended") : String(localized: "Answered"),
                     line: "")
    }
}
#endif
