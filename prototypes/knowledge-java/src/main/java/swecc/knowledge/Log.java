package swecc.knowledge;

import java.time.Instant;

/**
 * One line per record on stdout, in the key=value shape Go's log/slog prints, for example {@code
 * time=... level=INFO msg=applied event_type=message subject="message 7" outcome=stored}.
 */
final class Log {

    private Log() {}

    static void info(String message, Object... fields) {
        write("INFO", message, fields);
    }

    static void warn(String message, Object... fields) {
        write("WARN", message, fields);
    }

    static void error(String message, Object... fields) {
        write("ERROR", message, fields);
    }

    /** {@code fields} alternates keys and values. */
    private static void write(String level, String message, Object[] fields) {
        var line = new StringBuilder();
        line.append("time=").append(Instant.now());
        line.append(" level=").append(level);
        line.append(" msg=").append(quoted(message));
        for (int i = 0; i + 1 < fields.length; i += 2) {
            line.append(' ')
                    .append(fields[i])
                    .append('=')
                    .append(quoted(String.valueOf(fields[i + 1])));
        }
        System.out.println(line);
    }

    private static String quoted(String value) {
        boolean plain =
                !value.isEmpty() && value.chars().allMatch(c -> c > ' ' && c != '"' && c != '=');
        if (plain) {
            return value;
        }
        return '"' + value.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n") + '"';
    }
}
