package swecc.knowledge;

import java.io.Serial;
import java.util.List;

/** An event body this service cannot trust. The message lists field problems, never content. */
public final class MalformedEventException extends Exception {

    @Serial private static final long serialVersionUID = 1L;

    MalformedEventException(List<String> problems) {
        super(String.join("; ", problems));
    }
}
