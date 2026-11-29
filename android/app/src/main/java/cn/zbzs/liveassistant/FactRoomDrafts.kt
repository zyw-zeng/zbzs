package cn.zbzs.liveassistant

/** Keeps room input for this exact login within the current Activity. */
internal class FactRoomDrafts<Scope : Any, Editor : Any> {
    private var scope: Scope? = null
    private var roomId = ""
    private val editors = mutableMapOf<String, Editor>()

    fun useScope(next: Scope?) {
        if (scope === next) return
        scope = next
        roomId = ""
        editors.clear()
    }

    fun selection(owner: Scope): Editor? = if (scope === owner) editors[roomId] else null

    fun select(owner: Scope, target: String, create: () -> Editor): Editor? {
        if (scope !== owner || target.isEmpty()) return null
        roomId = target
        return editors.getOrPut(target, create)
    }

    fun isCurrent(owner: Scope, target: String, editor: Editor): Boolean =
        scope === owner && roomId == target && editors[target] === editor

    fun canEdit(owner: Scope, target: String, editor: Editor, busy: Boolean): Boolean =
        !busy && isCurrent(owner, target, editor)

    fun forEach(owner: Scope, action: (Editor) -> Unit) {
        if (scope === owner) editors.values.forEach(action)
    }
}
