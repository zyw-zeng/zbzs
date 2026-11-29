package cn.zbzs.liveassistant

fun main() {
    val current = " current "
    val next = "  改密码用十二字符啊啊啊  "
    check(passwordChangeInputProblem(current, next, next) == null)
    check(passwordChangeInputProblem(current, "😀".repeat(12), "😀".repeat(12)) == null)
    check(passwordChangeInputProblem(current, "😀".repeat(300), "😀".repeat(300)) == null)
    check(passwordChangeInputProblem(current, "😀".repeat(301), "😀".repeat(301)) != null)
    check(passwordChangeInputProblem("", next, next) != null)
    check(passwordChangeInputProblem(current, " ".repeat(12), " ".repeat(12)) != null)
    check(passwordChangeInputProblem(current, "12345678901", "12345678901") != null)
    check(passwordChangeInputProblem(current, next, next.trim()) != null)
    check(passwordChangeInputProblem(next, next, next) != null)

    check(passwordChangeFailure(422, "current_password_incorrect") == PasswordChangeFailure.INCORRECT)
    check(passwordChangeFailure(422, "password_unchanged") == PasswordChangeFailure.UNCHANGED)
    check(!passwordChangeFailure(422, "current_password_incorrect").checkLogin)
    check(passwordChangeFailure(401, "invalid_session").checkLogin)
    check(passwordChangeFailure(408, "") == PasswordChangeFailure.UNKNOWN)
    check(passwordChangeFailure(503, "") == PasswordChangeFailure.UNKNOWN)
    check(passwordChangeFailure(null, "") == PasswordChangeFailure.UNKNOWN)
    check(passwordChangeFailure(403, "account_disabled") == PasswordChangeFailure.REJECTED)

    val original = Any()
    val replacement = Any()
    check(passwordChangeMaySignOut(original, original, hasCredentials = true))
    check(passwordChangeMaySignOut(original, null, hasCredentials = false))
    check(!passwordChangeMaySignOut(original, null, hasCredentials = true))
    check(!passwordChangeMaySignOut(original, replacement, hasCredentials = true))
    check(sceneRecoveryGuidance("ended", "password_changed")?.reason?.contains("密码") == true)
    println("Merchant password change checks passed.")
}
