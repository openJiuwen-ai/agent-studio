# Studio Third-Party Database Secondary Development Guide

This guide shows you how to build your own "external extension package" that connects `studio-manager` to a third-party relational database — **without modifying the Studio product source code** (SQL Server is used as the full example; for DM (Dameng) / Oracle and others, follow the same steps and adapt the dialect rules).

**Scope notes**:

- **Scope**: this guide only covers the Java-side `studio-manager` (platform management-plane metadata storage). The Python-side `agent_builder` / `studio-builder` `STORE_DB_*` variables are **out of scope for this iteration** (small impact surface; can be a separate follow-up project if needed).  
- This is a **deployment-side external extension**: the extension package and dialect rules must be maintained by you and accepted per Section 9; after an upstream product upgrade, the rewrite rules may need re-testing or minor adjustments.  
- The SQL Server example in this guide can be followed step by step; **for DM / Oracle there is no complete copy-paste-ready rewrite code** — only the process is guaranteed to be the same (adapt dialect detection, `rewrite()`, profile, DDL). A DM8 example is provided in **Appendix A** (excerpted from the internal "Studio Database Type Switching Guide").  

- **Mechanism ≠ zero work**: most of the effort usually goes into the **full DDL translation** (the product has 100+ tables; the mapping table in Section 6.2 is a starting point, not the complete set). If the target database has high MySQL compatibility, the Interceptor rewrite surface may be small, but the DDL still needs polishing.

---

## 0. What the End Result Looks Like

In the end you will have an extension directory locally (name of your choice; `studio-db-ext` is used below):

```text
studio-db-ext/
  src/com/openjiuwen/studio/ext/
    ExtJdbcUrlDatabaseIdProvider.java
    VendorSqlRewriteInterceptor.java
    ExtDbAutoConfiguration.java
  src/META-INF/spring/
    org.springframework.boot.autoconfigure.AutoConfiguration.imports
  mapper/                           # Optional: external Mapper XML with databaseId=sqlserver
    AgentMapperSqlServer.xml        # Example: FROM_UNIXTIME → DATEADD
    McpServerRatingMapperSqlServer.xml       # Required: rating upsert → MERGE
    PeEvaluationTaskMapperSqlServer.xml      # Required: evaluation batch MERGE + queryByTaskIdAndStatus single quotes
  classes/                          # javac output (copy mapper into classes/ext-mapper/ before jarring)
  ext/
    studio-db-ext.jar               # The built extension package (goes into loader.path at runtime)
  lib/                              # Runtime JDBC drivers only (goes into loader.path)
    mssql-jdbc-x.y.z.jre11.jar
  lib-compile/                      # For javac only; must never go into loader.path
    mybatis-3.5.x.jar
    spring-context-*.jar …
    spring-beans / spring-core / spring-jcl …
  config/
    application-sqlserver.yml
  sql/
    ddl_sqlserver.sql               # Your translated table creation scripts
    ddl_knowledge_sqlserver.sql
    dml_empty.sql
  bin/
    start-with-ext.sh
```

At runtime, mount this directory into the manager container (e.g. at `/opt/ext`) and start the app with the wrapper script, so that **the extension jar + the JDBC drivers in `lib/`** land on the application classpath. `lib-compile/` is used only for local compilation; do not put it into `loader.path`, to avoid conflicts with the Spring/MyBatis versions shipped with the product.

---

## 1. How It Works (1-Minute Overview)

The product runs on MySQL syntax by default. When switching to a third-party database, inject the following through capabilities the product already exposes:

| What to do | Which open capability to use |
|---|---|
| Tell MyBatis "the current dialect is sqlserver/dm/…" | A custom `DatabaseIdProvider` (`@Primary` bean) |
| Rewrite MySQL-specific SQL fragments into target-database syntax | A MyBatis `Interceptor` (runtime rewriting) |
| Use database-specific SQL for individual statements | External Mapper XML (same namespace/id, statement carries `databaseId=sqlserver`; the external path in `mapper-locations` must come before the built-in one, see Step 3.6) |
| Load your extension jar and JDBC drivers | `PropertiesLauncher` + `-Dloader.path=...` (do not use `java -jar`) |
| Switch connection string, dialect, DDL paths | Environment variables / external `application-*.yml` |

Business REST endpoints stay unchanged; what changes is the **deployment and the extension package**.

> The Interceptor is suited for rewriting fragments that are still recognizable **after they have become `?`**: LIMIT / booleans / backticks / `UUID()` / `NOW()`, etc.  
> **`ON DUPLICATE KEY UPDATE`, `FROM_UNIXTIME`, double-quoted string literals, etc. must be handled with external Mappers** (Step 3.6).  
> Reason: at `StatementHandler.prepare` time the `BoundSql` already contains `?` and the ParameterMapping list is fixed; if you write `#{serverId}`-style placeholders back inside the Interceptor, they are emitted as literals and the parameter count no longer matches — guaranteed failure.  
> Do not do a global `"…"`→`'…'` replacement for double quotes in the Interceptor: with SQL Server's default `QUOTED_IDENTIFIER=ON`, double quotes are already legal identifiers, and blind rewriting causes collateral damage.  
> Do not expect the Interceptor to automatically rewrite bare MySQL `SELECT ... FOR UPDATE` either; the scheduled-task lock relies on Quartz `MSSQLDelegate`.

---

## 2. Prepare the Environment

1. JDK 17 (same as the product manager)  
2. Target database installed, able to create a database (example database name `agentbuilder`; product default deployments often use `agent-builder` — **the name is up to you, it just has to match the JDBC URL**)  
3. A runnable `studio-manager` image/process already exists (it may still be connected to the original database; you will switch later)  
4. Download the JDBC driver for the target database and put it into `studio-db-ext/lib/` (**drivers only**; this directory goes into the runtime `loader.path`)  
5. Prepare dependency jars for compilation, in **`studio-db-ext/lib-compile/`** (separate from `lib/`):
   - `mybatis-3.5.x.jar` (Interceptor API)
   - To compile `@Configuration`: `spring-context` / `spring-beans` / `spring-core` / `spring-jcl` (versions close to the product's are fine)

> You **must obtain the driver and compile-time dependency jars yourself** from the vendor / Maven Central; this guide does not ship binaries.  
> **Do not** copy the Spring/MyBatis jars from `lib-compile/` into `lib/` or into `loader.path`: the extension classes are already packaged into `studio-db-ext.jar`, and at runtime only the driver is needed; injecting the compile-time copies again could override the same libraries on the product classpath.

---

## 3. Write the Extension Code

The package name can be `com.openjiuwen.studio.ext` (example); you may change it to your company's package name, but the AutoConfiguration registration name must match.

### Step 3.1 Create Directories

```bash
mkdir -p studio-db-ext/src/com/openjiuwen/studio/ext
mkdir -p studio-db-ext/src/META-INF/spring
mkdir -p studio-db-ext/{classes,ext,lib,lib-compile,config,sql,bin,mapper}
```

### Step 3.2 Dialect Detection: `ExtJdbcUrlDatabaseIdProvider.java`

Create the file `studio-db-ext/src/com/openjiuwen/studio/ext/ExtJdbcUrlDatabaseIdProvider.java`:

```java
package com.openjiuwen.studio.ext;

import org.apache.ibatis.mapping.DatabaseIdProvider;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.Properties;

public class ExtJdbcUrlDatabaseIdProvider implements DatabaseIdProvider {
    private Properties properties;

    @Override
    public void setProperties(Properties p) {
        this.properties = p;
    }

    @Override
    public String getDatabaseId(DataSource dataSource) throws SQLException {
        try (Connection conn = dataSource.getConnection()) {
            String url = conn.getMetaData().getURL();
            System.out.println("[ExtJdbc] JDBC URL = " + url);
            if (url != null) {
                String u = url.toLowerCase();
                if (u.contains("jdbc:dm:") || u.contains(":dm://")) return "dm";
                if (u.contains("oracle") || u.contains(":thin:@")) return "oracle";
                if (u.contains("sqlserver") || u.contains("jdbc:sqlserver:")) {
                    System.out.println("[ExtJdbc] detected SQL Server -> sqlserver");
                    return "sqlserver";
                }
                if (u.contains("postgresql")) return "postgres";
                // Consistent with the product's built-in JdbcUrlDatabaseIdProvider:
                // jdbc:opengauss means the openGauss "MySQL compatibility mode" (DBCOMPATIBILITY='M')
                // officially supported by Studio; it should return mysql so the MySQL DDL/Mapper branch is
                // used. Do not map it to postgres.
                // Only return postgres when you explicitly use a PostgreSQL-compatible
                // database/protocol (URL usually contains postgresql).
                if (u.contains("mysql") || u.contains("mariadb") || u.contains("opengauss")) return "mysql";
            }
            String product = conn.getMetaData().getDatabaseProductName();
            if (product != null) {
                String p = product.toLowerCase();
                if (p.contains("dm") || p.contains("dameng")) return "dm";
                if (p.contains("oracle")) return "oracle";
                if (p.contains("microsoft") || p.contains("sql server")) return "sqlserver";
                // The openGauss driver often reports DatabaseProductName as PostgreSQL;
                // the product name alone is not enough — rely on whether the JDBC URL contains
                // opengauss (see above).
            }
            return null;
        }
    }
}
```

DM (Dameng) / Oracle: just make sure the URL hits one of the branches above. If you follow the **Appendix A recommended path** (DM8 + `COMPATIBLE_MODE=4` + the MySQL Mapper branch), **do not** let this Provider return `dm` for `jdbc:dm://` (remove/comment out the `dm` branch, or do not use this Provider in the DM scenario); otherwise you must additionally provide external Mappers with `databaseId=dm`.

### Step 3.3 SQL Rewriting: `VendorSqlRewriteInterceptor.java`

Create `VendorSqlRewriteInterceptor.java` (a fully runnable SQL Server version; for other databases, adapt `rewrite()`).

> **SQL Server pagination note (2012+, including Azure SQL Edge)**: `OFFSET/FETCH` **must** follow an `ORDER BY`. The product has many existence checks written as bare `LIMIT 1` (no `ORDER BY`), so you cannot blindly convert everything to `OFFSET 0 FETCH`. Rules:  
> - Existing `ORDER BY` → `OFFSET … FETCH …`  
> - Literal-only `LIMIT n`, no ordering → rewrite as `SELECT TOP (n) …` (inserted after the first `SELECT`/`SELECT DISTINCT`)  
> - Parameterized-only `LIMIT ?`, no ordering → **do not** rewrite to `TOP (?)` (the `?` would move to the front of the statement and earlier condition parameters would bind incorrectly); rewrite to `ORDER BY (SELECT NULL) OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY`, keeping the placeholder at the end  
> - `LIMIT … OFFSET …` or `LIMIT offset,count` with no ordering → first add `ORDER BY (SELECT NULL)`, then `OFFSET/FETCH` (arbitrary-row semantics, close to MySQL's unordered LIMIT)  
> - A bare `LIMIT n`/`LIMIT ?` is only rewritten when the statement (or subquery) is `SELECT` or `INSERT ... SELECT`; `UPDATE`/`DELETE ... LIMIT n` throws `IllegalArgumentException` on purpose (the rewrite would either widen the affected rows or emit invalid SQL Server syntax). Use an external Mapper for such DML.   
>
> **Time functions / timezone policy**: the product defaults to `spring.jackson.time-zone: GMT+8`. MySQL `NOW()` generally follows the wall-clock time of the **session/database timezone**. The examples in this guide rewrite `NOW()` to **`SYSDATETIME()`** (SQL Server instance local time); configure the target database timezone (or the container `TZ`) to the same **GMT+8** as the application to avoid silent drift in created/updated timestamps. If you insist on storing UTC in the database, use `SYSUTCDATETIME()` instead, but you must also interpret Jackson/business display consistently as UTC and change the time functions in the external Mappers. `FROM_UNIXTIME`/`DATEADD` operate on **Unix epoch seconds** (UTC origin), which is a separate concern from "whether `NOW` uses local time or UTC" — do not mix them up.  
>
> **Hard constraint**: this Interceptor example serves SQL Server only. The startup script / `loader.path` **must only** load the extension jar when switched to the target database; when rolling back to MySQL, restore the original `entrypoint` and stop mounting the extension (even though the interceptor short-circuits on `databaseId`, do not leave the extension on the default startup path).

```java
package com.openjiuwen.studio.ext;

import org.apache.ibatis.executor.statement.StatementHandler;
import org.apache.ibatis.mapping.BoundSql;
import org.apache.ibatis.mapping.MappedStatement;
import org.apache.ibatis.mapping.ParameterMapping;
import org.apache.ibatis.plugin.Interceptor;
import org.apache.ibatis.plugin.Intercepts;
import org.apache.ibatis.plugin.Invocation;
import org.apache.ibatis.plugin.Plugin;
import org.apache.ibatis.plugin.Signature;
import org.apache.ibatis.reflection.MetaObject;
import org.apache.ibatis.reflection.SystemMetaObject;

import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.ArrayDeque;
import java.util.Collections;
import java.util.Deque;
import java.util.List;
import java.util.Properties;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

@Intercepts({
    @Signature(type = StatementHandler.class, method = "prepare",
        args = {Connection.class, Integer.class})
})
public class VendorSqlRewriteInterceptor implements Interceptor {

    private static final Pattern LIMIT_OFFSET =
        Pattern.compile("(?i)\\blimit\\s+(\\d+|\\?)\\s+offset\\s+(\\d+|\\?)");
    private static final Pattern LIMIT_COMMA =
        Pattern.compile("(?i)\\blimit\\s+(\\d+|\\?)\\s*,\\s*(\\d+|\\?)");
    private static final Pattern LIMIT_ONLY =
        Pattern.compile("(?i)\\blimit\\s+(\\d+|\\?)");
    private static final Pattern ORDER_BY =
        Pattern.compile("(?i)\\border\\s+by\\b");
    private static final Pattern SELECT_HEAD =
        Pattern.compile("(?i)\\bselect\\s+(distinct\\s+)?");
    private static final Pattern FETCH_NEXT_ZERO =
        Pattern.compile("(?i)\\boffset\\s+(\\d+|\\?)\\s+rows\\s+fetch\\s+next\\s+0\\s+rows\\s+only");
    private static final Pattern FETCH_NEXT_PARAM =
        Pattern.compile("(?i)\\bfetch\\s+next\\s+\\?\\s+rows\\s+only\\s*$");

    @Override
    public Object intercept(Invocation invocation) throws Throwable {
        StatementHandler handler = (StatementHandler) invocation.getTarget();
        // Only rewrite when the current DatabaseId is sqlserver, so MySQL SQL is not
        // accidentally rewritten if the extension jar is still loaded after a rollback
        String databaseId = currentDatabaseId(handler);
        if (!"sqlserver".equalsIgnoreCase(databaseId)) {
            if (databaseId == null) {
                System.out.println("[VendorSqlRewrite] WARN: databaseId unresolved; skip rewrite");
            }
            return invocation.proceed();
        }
        BoundSql boundSql = handler.getBoundSql();
        String sql = boundSql.getSql();
        if (sql == null) {
            return invocation.proceed();
        }
        String originalSql = sql;
        String lower = sql.toLowerCase();
        if (needsRewrite(sql, lower)) {
            String rewritten = rewrite(sql);
            if (!rewritten.equals(sql)) {
                SystemMetaObject.forObject(boundSql).setValue("sql", rewritten);
                // For limit ? offset ? → OFFSET ? FETCH ?, the two ? placeholders are
                // textually identical, so the ParameterMapping order must be swapped
                swapLimitOffsetParameterOrder(originalSql, boundSql);
                sql = rewritten;
                lower = sql.toLowerCase();
                System.out.println("[VendorSqlRewrite] rewrote dialect fragments");
            }
        }
        if (lower.contains("fetch next")) {
            clampZeroFetch(boundSql);
        }
        return invocation.proceed();
    }

    /**
     * Reads Configuration.databaseId. With multiple Plugin layers, {@code invocation.getTarget()}
     * may be a JDK dynamic proxy; under Java 17 you cannot reflect {@code Proxy.h}, so you must
     * unwrap via {@link Proxy#getInvocationHandler(Object)}.
     */
    static String currentDatabaseId(Object handler) {
        try {
            Object raw = unwrapMybatisTarget(handler);
            MetaObject meta = SystemMetaObject.forObject(raw);
            MappedStatement ms = (MappedStatement) meta.getValue("delegate.mappedStatement");
            if (ms == null || ms.getConfiguration() == null) {
                return null;
            }
            return ms.getConfiguration().getDatabaseId();
        } catch (Exception e) {
            System.out.println("[VendorSqlRewrite] WARN: resolve databaseId failed: " + e);
            return null;
        }
    }

    /** Recursively unwraps MyBatis {@link Plugin} wrappers to get the original StatementHandler (e.g. RoutingStatementHandler). */
    static Object unwrapMybatisTarget(Object handler) {
        Object current = handler;
        for (int i = 0; i < 16 && current != null; i++) {
            if (!Proxy.isProxyClass(current.getClass())) {
                return current;
            }
            InvocationHandler ih = Proxy.getInvocationHandler(current);
            if (!(ih instanceof Plugin)) {
                return current;
            }
            // Plugin.target is private, read it via MetaObject; do not reflect Proxy.h
            // (Java 17 throws InaccessibleObjectException)
            Object next = SystemMetaObject.forObject(ih).getValue("target");
            if (next == null) {
                return current;
            }
            current = next;
        }
        return current;
    }

    // Do not handle ON DUPLICATE KEY UPDATE inside the Interceptor:
    // at prepare time BoundSql is already ? + ParameterMapping, so replacing the whole
    // statement with a MERGE containing #{...} cannot be rebound.
    // Use the external Mapper from Step 3.6 for the rating upsert (MERGE with databaseId=sqlserver).
    private static boolean needsRewrite(String sql, String lower) {
        return lower.contains("limit")
            || lower.contains(" false") || lower.contains(" true")
            || lower.contains("=false") || lower.contains("=true")
            || lower.contains(" is true") || lower.contains(" is false")
            || sql.indexOf('`') >= 0
            || lower.contains("uuid(") || lower.contains("now(");
    }

    /** Full SQL Server rules; for DM/Oracle adapt this method to the vendor syntax */
    static String rewrite(String sql) {
        String s = sql;
        s = s.replaceAll("`([^`]+)`", "[$1]");                 // backticks -> []
        s = s.replaceAll("(?i)\\bUUID\\s*\\(\\s*\\)", "NEWID()");
        // Aligned with the product's jackson GMT+8: use instance local time (set the SQL Server/container
        // timezone to GMT+8). If you choose the UTC strategy, change to SYSUTCDATETIME().
        s = s.replaceAll("(?i)\\bNOW\\s*\\(\\s*\\)", "SYSDATETIME()");
        // Nullable columns: in MySQL "NULL IS NOT true" is true; in SQL Server "NULL <> 1" is UNKNOWN.
        // Columns in this repo such as t_agent_workflow.deleted (AgentMapper uses deleted IS NOT true)
        // must be handled NULL-safe.
        // ISNULL(col,0)<>1 ≈ IS NOT true; ISNULL(col,0)=1 ≈ IS true;
        // ISNULL(col,1)<>0 ≈ IS NOT false; ISNULL(col,1)=0 ≈ IS false.
        s = s.replaceAll("(?i)([\\w.\\[\\]`]+)\\s+is\\s+not\\s+true\\b", "ISNULL($1, 0) <> 1");
        s = s.replaceAll("(?i)([\\w.\\[\\]`]+)\\s+is\\s+not\\s+false\\b", "ISNULL($1, 1) <> 0");
        s = s.replaceAll("(?i)([\\w.\\[\\]`]+)\\s+is\\s+true\\b", "ISNULL($1, 0) = 1");
        s = s.replaceAll("(?i)([\\w.\\[\\]`]+)\\s+is\\s+false\\b", "ISNULL($1, 1) = 0");
        s = s.replaceAll("(?i)=\\s*true\\b", "= 1");
        s = s.replaceAll("(?i)=\\s*false\\b", "= 0");

        // OFFSET/FETCH requires ORDER BY (SQL Server 2012+).
        // Without ordering: literal LIMIT n → TOP; parameterized LIMIT ? → trailing OFFSET 0 FETCH
        // (never TOP(?), otherwise the ? moves to the front and binds wrongly);
        // with offset, add ORDER BY (SELECT NULL). Parameterized limit ? offset ? → OFFSET ? FETCH ?
        // still requires swapLimitOffsetParameterOrder afterwards.
        Matcher m = LIMIT_OFFSET.matcher(s);
        if (m.find()) {
            String tail = hasOrderBy(s, m.start())
                ? "OFFSET $2 ROWS FETCH NEXT $1 ROWS ONLY"
                : "ORDER BY (SELECT NULL) OFFSET $2 ROWS FETCH NEXT $1 ROWS ONLY";
            return m.replaceAll(tail);
        }
        // MySQL LIMIT offset,count → parameter order is already (offset,count), matching OFFSET/FETCH; no remapping needed
        m = LIMIT_COMMA.matcher(s);
        if (m.find()) {
            String tail = hasOrderBy(s, m.start())
                ? "OFFSET $1 ROWS FETCH NEXT $2 ROWS ONLY"
                : "ORDER BY (SELECT NULL) OFFSET $1 ROWS FETCH NEXT $2 ROWS ONLY";
            return m.replaceAll(tail);
        }
        m = LIMIT_ONLY.matcher(s);
        if (m.find()) {
            String n = m.group(1);
            int limitPos = m.start();
            String stripped = m.replaceFirst("");
            // A bare LIMIT (no OFFSET) can only be rewritten on SELECT statements.
            // On UPDATE/DELETE ... LIMIT n, deleting or relocating the LIMIT either
            // widens the affected rows or yields SQL Server syntax errors — fail fast
            // on the original SQL instead of silently changing semantics.
            requireSelectForLimit(s, limitPos);
            boolean ordered = hasOrderBy(s, limitPos);
            if ("?".equals(n)) {
                // Parameterized bare LIMIT ?: the placeholder must stay at the end;
                // injectTop would move the ? to the SELECT head
                s = m.replaceAll(ordered
                    ? "OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY"
                    : "ORDER BY (SELECT NULL) OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY");
            } else if (ordered) {
                s = m.replaceAll("OFFSET 0 ROWS FETCH NEXT $1 ROWS ONLY");
            } else {
                s = injectTop(stripped, n, limitPos);
            }
        }
        if (FETCH_NEXT_ZERO.matcher(s).find()) {
            s = FETCH_NEXT_ZERO.matcher(s)
                .replaceAll("OFFSET $1 ROWS FETCH NEXT 1 ROWS ONLY");
            s = forceEmptyBeforeOffset(s);
        }
        return s;
    }

    /**
     * Position where the query fragment containing {@code pos} starts: the character
     * right after the nearest enclosing '(' to its left, or 0 at the top level.
     */
    static int enclosingStart(String sql, int pos) {
        Deque<Integer> starts = new ArrayDeque<>();
        starts.push(0);
        int depth = 0;
        boolean inQuote = false;
        for (int i = 0; i < pos && i < sql.length(); i++) {
            char c = sql.charAt(i);
            if (c == '\'') {
                inQuote = !inQuote;
                continue;
            }
            if (inQuote) {
                continue;
            }
            if (c == '(') {
                depth++;
                starts.push(i + 1);
            } else if (c == ')') {
                if (depth > 0) {
                    depth--;
                    starts.pop();
                }
            }
        }
        return starts.peek();
    }

    /**
     * Strips leading whitespace and SQL comments (block comments and -- line comments)
     * so statement-head checks see the first keyword, not a leading hint comment.
     */
    static String stripLeadingComments(String sql) {
        int i = 0;
        while (i < sql.length()) {
            char c = sql.charAt(i);
            if (Character.isWhitespace(c)) {
                i++;
            } else if (sql.startsWith("/*", i)) {
                int end = sql.indexOf("*/", i + 2);
                if (end < 0) {
                    return "";
                }
                i = end + 2;
            } else if (sql.startsWith("--", i)) {
                int end = sql.indexOf('\n', i + 2);
                if (end < 0) {
                    return "";
                }
                i = end + 1;
            } else {
                break;
            }
        }
        return sql.substring(i);
    }

    /**
     * A bare LIMIT rewrite is only valid when the statement containing it (the query
     * level at {@code pos}, possibly a subquery) is a SELECT or INSERT ... SELECT;
     * fail fast on other DML (UPDATE/DELETE ... LIMIT).
     */
    static void requireSelectForLimit(String sql, int pos) {
        int start = enclosingStart(sql, pos);
        String block = sql.substring(start);
        String head = stripLeadingComments(block).toLowerCase();
        boolean selectOrCte = head.startsWith("select") || head.startsWith("with");
        boolean insertSelect = head.startsWith("insert")
            && SELECT_HEAD.matcher(block).find();
        if (!selectOrCte && !insertSelect) {
            throw new IllegalArgumentException(
                "Bare LIMIT without OFFSET is only supported on SELECT statements: " + block);
        }
    }

    /**
     * Whether the query level that owns the LIMIT at {@code pos} already has an ORDER BY.
     * The LIMIT may sit inside a subquery (e.g. DELETE ... WHERE id NOT IN (SELECT ...
     * ORDER BY ... LIMIT n)); only an ORDER BY at the same query level counts, while an
     * ORDER BY inside a nested subquery or a string literal does not satisfy SQL Server's
     * OFFSET/FETCH requirement.
     */
    static boolean hasOrderBy(String sql, int pos) {
        String block = sql.substring(enclosingStart(sql, pos), pos);
        StringBuilder topLevel = new StringBuilder(block.length());
        int depth = 0;
        boolean inQuote = false;
        for (int i = 0; i < block.length(); i++) {
            char c = block.charAt(i);
            if (c == '\'') {
                inQuote = !inQuote;
                topLevel.append(' ');
                continue;
            }
            if (inQuote) {
                continue;
            }
            if (c == '(') {
                depth++;
            } else if (c == ')') {
                if (depth > 0) {
                    depth--;
                }
            } else if (depth == 0) {
                topLevel.append(c);
            }
        }
        return ORDER_BY.matcher(topLevel).find();
    }

    /**
     * Inserts TOP (n) after the first top-level SELECT / SELECT DISTINCT of the query level
     * that owns the LIMIT (never call with ?). Nested subquery SELECTs and the SELECT inside
     * a CTE are not injection points, so INSERT ... SELECT and WITH ... SELECT keep TOP on
     * the query that owns the LIMIT.
     */
    static String injectTop(String sql, String n, int limitPos) {
        int start = enclosingStart(sql, limitPos);
        StringBuilder shallow = new StringBuilder(sql.length());
        int depth = 0;
        boolean inQuote = false;
        for (int i = 0; i < sql.length(); i++) {
            char c = sql.charAt(i);
            if (i < start) {
                shallow.append(' ');
                continue;
            }
            if (inQuote) {
                if (c == '\'') {
                    inQuote = false;
                }
                shallow.append(' ');
                continue;
            }
            if (c == '\'') {
                inQuote = true;
                shallow.append(' ');
            } else if (c == '(') {
                depth++;
                shallow.append(' ');
            } else if (c == ')') {
                if (depth > 0) {
                    depth--;
                }
                shallow.append(' ');
            } else if (depth > 0) {
                shallow.append(' ');
            } else {
                shallow.append(c);
            }
        }
        Matcher sel = SELECT_HEAD.matcher(shallow);
        if (!sel.find()) {
            return sql;
        }
        String distinct = sel.group(1) == null ? "" : sel.group(1);
        return sql.substring(0, sel.start())
            + "SELECT " + distinct + "TOP (" + n + ") "
            + sql.substring(sel.end());
    }

    /**
     * After rewriting {@code limit ? offset ?} into {@code OFFSET ? FETCH ?},
     * the ?s in BoundSql still bind in the original order (limit, offset) and must be swapped
     * to (offset, limit).
     * Corresponding product example: AgentMapper.queryAgentList's {@code limit #{limit} offset #{offset}}.
     */
    static void swapLimitOffsetParameterOrder(String originalSql, BoundSql boundSql) {
        if (originalSql == null || boundSql == null) return;
        Matcher m = LIMIT_OFFSET.matcher(originalSql);
        if (!m.find()) return;
        if (!"?".equals(m.group(1)) || !"?".equals(m.group(2))) return;
        int qBefore = 0;
        for (int i = 0; i < m.start(); i++) {
            if (originalSql.charAt(i) == '?') qBefore++;
        }
        List<ParameterMapping> mappings = boundSql.getParameterMappings();
        if (mappings == null || mappings.size() <= qBefore + 1) return;
        List<ParameterMapping> mutable = new ArrayList<>(mappings);
        Collections.swap(mutable, qBefore, qBefore + 1);
        SystemMetaObject.forObject(boundSql).setValue("parameterMappings", mutable);
    }

    static boolean clampZeroFetch(BoundSql boundSql) {
        String sql = boundSql.getSql();
        if (sql == null) return false;
        Matcher lit = FETCH_NEXT_ZERO.matcher(sql);
        if (lit.find()) {
            String patched = forceEmptyBeforeOffset(sql);
            patched = FETCH_NEXT_ZERO.matcher(patched)
                .replaceAll("OFFSET $1 ROWS FETCH NEXT 1 ROWS ONLY");
            SystemMetaObject.forObject(boundSql).setValue("sql", patched);
            return true;
        }
        String trimmed = sql.trim().replaceAll(";\\s*$", "");
        if (!FETCH_NEXT_PARAM.matcher(trimmed).find()) return false;
        List<ParameterMapping> mappings = boundSql.getParameterMappings();
        if (mappings == null || mappings.isEmpty()) return false;
        ParameterMapping fetchPm = mappings.get(mappings.size() - 1);
        Object val = readParam(boundSql, fetchPm.getProperty());
        if (!(val instanceof Number) || ((Number) val).longValue() != 0L) return false;
        SystemMetaObject.forObject(boundSql).setValue("sql", forceEmptyBeforeOffset(sql));
        writeParam(boundSql, fetchPm.getProperty(), 1);
        return true;
    }

    /**
     * Forces an empty result when FETCH 0. Do not hard-insert "AND 1=0": it is illegal without a
     * WHERE clause, and replaceFirst(ORDER BY) may hit a subquery. Prefer rewriting an existing
     * WHERE into WHERE 1=0 AND …; otherwise insert WHERE 1=0 before the ORDER BY (or the OFFSET
     * itself) nearest to OFFSET.
     */
    private static String forceEmptyBeforeOffset(String sql) {
        Matcher where = Pattern.compile("(?i)\\bwhere\\b").matcher(sql);
        if (where.find()) {
            return where.replaceFirst("WHERE 1 = 0 AND");
        }
        Matcher offset = Pattern.compile("(?i)\\soffset\\s+").matcher(sql);
        if (offset.find()) {
            int offsetAt = offset.start();
            String before = sql.substring(0, offsetAt);
            String after = sql.substring(offsetAt);
            Matcher ob = Pattern.compile("(?i)\\border\\s+by\\b").matcher(before);
            int lastOb = -1;
            while (ob.find()) {
                lastOb = ob.start();
            }
            if (lastOb >= 0) {
                return before.substring(0, lastOb) + " WHERE 1 = 0 " + before.substring(lastOb) + after;
            }
            return before + " WHERE 1 = 0 " + after;
        }
        return sql + " WHERE 1 = 0";
    }

    private static Object readParam(BoundSql boundSql, String prop) {
        try {
            if (boundSql.hasAdditionalParameter(prop)) {
                return boundSql.getAdditionalParameter(prop);
            }
            Object po = boundSql.getParameterObject();
            if (po == null) return null;
            MetaObject meta = SystemMetaObject.forObject(po);
            if (meta.hasGetter(prop)) return meta.getValue(prop);
            if (meta.hasGetter("pageSize")) return meta.getValue("pageSize");
        } catch (Exception ignored) { }
        return null;
    }

    private static void writeParam(BoundSql boundSql, String prop, Object value) {
        try {
            if (boundSql.hasAdditionalParameter(prop)) {
                boundSql.setAdditionalParameter(prop, value);
            }
            Object po = boundSql.getParameterObject();
            if (po == null) return;
            MetaObject meta = SystemMetaObject.forObject(po);
            if (meta.hasSetter(prop)) meta.setValue(prop, value);
            else if (meta.hasSetter("pageSize")) meta.setValue("pageSize", value);
        } catch (Exception ignored) { }
    }

    @Override
    public Object plugin(Object target) {
        return Plugin.wrap(target, this);
    }

    @Override
    public void setProperties(Properties properties) { }
}
```

> **Minimal self-check (Java 17)**: after `Plugin.wrap`, the code must still be able to read `sqlserver`. Verify with the following skeleton in a unit test / small main (the `rawHandler` needs a stub with `delegate.mappedStatement.configuration.databaseId=sqlserver` or a real RoutingStatementHandler):
>
> ```java
> StatementHandler wrapped = (StatementHandler) Plugin.wrap(rawHandler, new VendorSqlRewriteInterceptor());
> // Wrong: reflect Proxy.h → usually null under Java 17
> // Right: currentDatabaseId(wrapped) must still return "sqlserver"
> assert "sqlserver".equalsIgnoreCase(VendorSqlRewriteInterceptor.currentDatabaseId(wrapped));
> ```

### Step 3.4 Register Beans: `ExtDbAutoConfiguration.java`

```java
package com.openjiuwen.studio.ext;

import org.apache.ibatis.mapping.DatabaseIdProvider;
import org.apache.ibatis.plugin.Interceptor;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Primary;

@Configuration
public class ExtDbAutoConfiguration {

    @Bean
    @Primary
    public DatabaseIdProvider extDatabaseIdProvider() {
        return new ExtJdbcUrlDatabaseIdProvider();
    }

    @Bean
    public Interceptor vendorSqlRewriteInterceptor() {
        return new VendorSqlRewriteInterceptor();
    }
}
```

### Step 3.5 Spring Boot Auto-Configuration Manifest

Create `studio-db-ext/src/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports` with **exactly one line**:

```text
com.openjiuwen.studio.ext.ExtDbAutoConfiguration
```

### Step 3.6 External Mappers (for whole statements the Interceptor cannot handle well)

For statements the Interceptor cannot rewrite or should not rewrite (typically `FROM_UNIXTIME`, whole upserts, MySQL-style double-quoted strings), use external statements with the **same namespace, same id, and `databaseId="sqlserver"`**. MyBatis selects the statement based on its **`databaseId` attribute**, not on "earlier path overrides the SQL text".

1. Create e.g. `AgentMapperSqlServer.xml` under `studio-db-ext/mapper/` (the key point is writing `FROM_UNIXTIME(updated_at/1000)` as `DATEADD(...)`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN"
  "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="com.openjiuwen.studio.agent.manager.mapper.AgentMapper">
  <!-- Same id as the product's built-in statement; selected only when the DatabaseIdProvider returns sqlserver -->
  <select id="selectByProjectIdAndSearchKey" databaseId="sqlserver"
          resultType="com.openjiuwen.studio.agent.manager.dto.AgentApplicationInfo">
    SELECT * FROM (
      SELECT agent_id AS id, name, icon, description, type, workspace_id,
             updated_on AS updated_at, prologue
      FROM t_agent
      WHERE project_id = #{projectId,jdbcType=VARCHAR} AND deleted = 0
      UNION ALL
      SELECT id, name, avatar AS icon, description, workflow_type AS type, workspace_id,
             DATEADD(SECOND, CAST(updated_at / 1000 AS INT),
                     CAST('1970-01-01' AS datetime2)) AS updated_at,
             NULL AS prologue
      FROM t_agent_workflow
      WHERE project_id = #{projectId,jdbcType=VARCHAR}
        AND (deleted IS NULL OR deleted = 0)
    ) t
    ORDER BY updated_at DESC
  </select>
</mapper>
```

> The above is a **shape example**: fill in the `<if>` conditions by comparing with the product's built-in statement of the same name; **do not** add `OFFSET/FETCH` on your own — the original statement has no pagination, and hard-coding `FETCH NEXT 100` would silently truncate. For nullable `deleted`, use `(deleted IS NULL OR deleted = 0)`, not `deleted <> 1`.

2. **`ON DUPLICATE KEY UPDATE` (required; all known occurrences in the repo)**: do **not** rewrite the whole statement into a MERGE with `#{...}` inside the Interceptor. The current product mappers contain exactly two ODKU statements, both needing external `databaseId="sqlserver"` statements:

| Mapper statement | Scenario |
|---|---|
| `McpServerRatingMapper.insertRating` | MCP rating upsert (dynamic branch: ODKU unless postgres) |
| `PeEvaluationTaskMapper.batchInsertEvalResult` | Prompt engineering: batch upsert of evaluation results |

**(a) Rating** — `mapper/McpServerRatingMapperSqlServer.xml`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN"
  "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="com.openjiuwen.studio.agent.manager.mapper.McpServerRatingMapper">
  <update id="insertRating" databaseId="sqlserver">
    MERGE INTO ws_mcp_server_rating AS target
    USING (SELECT #{serverId} AS server_id,
                  #{tenantId} AS tenant_id,
                  #{score} AS score) AS source
    ON (target.server_id = source.server_id AND target.tenant_id = source.tenant_id)
    WHEN MATCHED THEN
      UPDATE SET score = source.score,
                 updated_date = SYSDATETIME()
    WHEN NOT MATCHED THEN
      INSERT (server_id, tenant_id, score, created_date, updated_date)
      VALUES (source.server_id, source.tenant_id, source.score,
              SYSDATETIME(), SYSDATETIME());
  </update>
</mapper>
```

**(b) Evaluation task** — `mapper/PeEvaluationTaskMapperSqlServer.xml` (shape example; fill in fields/typeHandlers by comparing with the product's built-in statement).  
The same file must cover two statements: the batch upsert (MERGE) **and** `queryByTaskIdAndStatus` (the built-in version uses double-quoted strings, which SQL Server treats as identifiers).  
**Do not** reference the built-in `resultMap` (see the "self-contained resultMap" note below):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN"
  "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="com.openjiuwen.studio.prompt.engineering.mapper.PeEvaluationTaskMapper">
  <!-- Self-contained: when ext-mapper loads before the built-in mappers, the built-in
       EvaluationTaskBaseMap does not exist yet; referencing it would leave the statement
       in incomplete/pending and later conflict with the default statement. Use an
       independent id; do not reuse the built-in name. -->
  <resultMap id="SqlServerEvaluationTaskBaseMap"
             type="com.openjiuwen.studio.prompt.engineering.entity.PeEvaluationTask">
    <id property="id" column="id" jdbcType="VARCHAR"/>
    <result property="name" column="name" jdbcType="VARCHAR"/>
    <result property="method" column="method" jdbcType="VARCHAR"/>
    <result property="taskId" column="task_id" jdbcType="VARCHAR"/>
    <result property="testSetId" column="test_set_id" jdbcType="VARCHAR"/>
    <result property="description" column="description" jdbcType="VARCHAR"/>
    <result property="regularExpression" column="regular_expression" jdbcType="VARCHAR"/>
    <result property="evalModelConfig" column="eval_model_config" jdbcType="OTHER"
            typeHandler="com.openjiuwen.studio.prompt.engineering.mapper.handler.ModelConfigHandler"/>
    <result property="createdOn" column="created_on" jdbcType="TIMESTAMP"/>
    <result property="updatedOn" column="updated_on" jdbcType="TIMESTAMP"/>
    <result property="status" column="status" jdbcType="VARCHAR"/>
    <result property="creator" column="creator" jdbcType="VARCHAR"/>
    <result property="prompts" column="prompts" jdbcType="OTHER"
            typeHandler="com.openjiuwen.studio.prompt.engineering.mapper.handler.JsonArrayPromptHandler"/>
    <result property="workspaceId" column="workspace_id" jdbcType="VARCHAR"/>
  </resultMap>

  <!-- Built-in: status in ("pending", …); under QUOTED_IDENTIFIER=ON this fails with Invalid column name -->
  <select id="queryByTaskIdAndStatus" databaseId="sqlserver"
          resultMap="SqlServerEvaluationTaskBaseMap">
    SELECT *
    FROM t_pe_evaluation_task
    WHERE task_id = #{taskId}
      AND status IN ('pending', 'running', 'pausing', 'retrying')
      AND workspace_id = #{workspaceId}
  </select>

  <insert id="batchInsertEvalResult" databaseId="sqlserver">
    MERGE INTO t_pe_evaluation_result AS target
    USING (
      SELECT * FROM (VALUES
      <foreach collection="results" item="item" separator=",">
        (#{item.id,jdbcType=VARCHAR},
         #{item.evaluationTaskId,jdbcType=VARCHAR},
         #{item.promptId,jdbcType=VARCHAR},
         #{item.testNum,jdbcType=INTEGER},
         #{item.generateResult,jdbcType=VARCHAR},
         #{item.evalResult,typeHandler=com.openjiuwen.studio.prompt.engineering.mapper.handler.EvalResultHandler},
         #{item.evalFailedReason,jdbcType=VARCHAR},
         #{item.workspaceId,jdbcType=VARCHAR})
      </foreach>
      ) AS v(id, evaluation_task_id, prompt_id, test_num,
             generate_result, eval_result, eval_failed_reason, workspace_id)
    ) AS source
    <!-- Aligned with the table UNIQUE (evaluation_task_id, prompt_id, test_num); do not match by id.
         On retry the caller generates a new UUID (EvaluationPromptHandler) with the same triple
         but a different id; matching by id would take the NOT MATCHED path, insert again, and then
         hit the unique key conflict. MySQL ODKU effectively does id=VALUES(id). -->
    ON (target.evaluation_task_id = source.evaluation_task_id
        AND target.prompt_id = source.prompt_id
        AND target.test_num = source.test_num)
    WHEN MATCHED THEN
      UPDATE SET id = source.id,
                 generate_result = source.generate_result,
                 eval_result = source.eval_result,
                 eval_failed_reason = source.eval_failed_reason
    WHEN NOT MATCHED THEN
      INSERT (id, evaluation_task_id, prompt_id, test_num,
              generate_result, eval_result, eval_failed_reason, workspace_id)
      VALUES (source.id, source.evaluation_task_id, source.prompt_id, source.test_num,
              source.generate_result, source.eval_result, source.eval_failed_reason,
              source.workspace_id);
  </insert>
</mapper>
```

> SQL Server `MERGE` should end with a semicolon. After a product upgrade, search again for `(?i)on duplicate key update` as well as double-quoted literals like `in ("…")` / `= "…"`; if new statements appear, add external Mappers for them too.  
>
> **Conflict key**: the real unique key of `t_pe_evaluation_result` is `(evaluation_task_id, prompt_id, test_num)`, not `id`. `MERGE … ON` must match on it, and the `UPDATE` must set `id = source.id` (aligning with the built-in `id = VALUES(id)`).  
>
> **Batch limit**: `USING (VALUES …)` allows at most **1000** rows per statement (error 10738). The product's `batchInsertEvalResult` caller does not chunk; when there are many prompts/results, either chunk the calls on the business side, switch to a temp table + `MERGE` approach, or document in the external Mapper "≤1000 per call; more always fails".  
>
> **Double-quoted strings**: do not replace them globally in `rewrite()`. The SQL Server JDBC driver defaults to `QUOTED_IDENTIFIER=ON`, where double quotes denote identifiers; the known breakage point in the repo is `PeEvaluationTaskMapper.queryByTaskIdAndStatus` (see above). After upgrades, re-scan with  
> `rg 'in\s*\(\s*"|=\s*"[a-zA-Z]' --glob '*Mapper*.xml'`.  
>
> **Self-contained resultMap (must read)**: when `ext-mapper` must be listed before the built-in mappers, the external statements **must not** reference a `resultMap` defined only in the built-in XML. Otherwise the dedicated statement enters incomplete/pending because the resultMap is not registered yet (the id is not in `mappedStatements` at that point), the built-in default statement is then registered normally, and when the pending dedicated statement registers it triggers `already contains key`. Solution: in the external XML **copy the mapping with an independent id** (like `SqlServerEvaluationTaskBaseMap` above), or switch to `resultType` (you must verify on your own whether auto-mapping can cover the built-in typeHandlers such as `ModelConfigHandler` / `JsonArrayPromptHandler`).

3. **`mapper-locations` and loading semantics** (easily misunderstood; read it this way):

   - **Selection basis**: for the same namespace/id, which statement is used is decided by matching the statement's `databaseId` against the current `DatabaseIdProvider` result; the built-in default statements without `databaseId` rely on the dynamic `_databaseId` and are **not** overridden just because you "added an extra external file path".
   - **Why the external path still must come before the built-in one**: within each Mapper resource, statements matching the current `databaseId` are registered first, then the default statements without `databaseId` are attempted; if an id already exists and the registered statement has a non-empty `databaseId`, the default statement is skipped. Across files: if the built-in default statement registered first, registering a same-id `databaseId=sqlserver` statement afterwards triggers StrictMap **already contains key**. Putting `classpath:ext-mapper/*.xml` **before** `classpath*:mapper/...` ensures the statements carrying `databaseId` **register successfully first**, after which the built-in defaults are skipped — it is **not** "path order = SQL override priority".
   - **External statements must be self-contained**: if a dedicated statement references a `resultMap`/`parameterMap` that only exists in the built-in XML, it goes to pending and **fails to register first**, defeating the earlier-path protection (see "self-contained resultMap" above).
   - **About `classpath*:mapper/*.xml` and `**/*.xml`**: both match the same set of built-in resources; already-loaded resources are skipped via `isResourceLoaded`, so you **cannot** rely on the order between these two lines for deduplication or to raise external Mapper priority. The product ships these two lines by default; keep them in the external profile. The key is the **additional** `ext-mapper` entry, placed **first**.

---

## 4. Compile and Package the Jar

Run in the `studio-db-ext` directory (adjust the classpath to your local jar file names):

```bash
cd studio-db-ext

# Compile (dependencies come from lib-compile/, not lib/)
# Linux / macOS: classpath separator is colon :
javac --release 17 \
  -cp "lib-compile/mybatis-3.5.17.jar:lib-compile/spring-context-6.2.8.jar:lib-compile/spring-beans-6.2.8.jar:lib-compile/spring-core-6.2.8.jar:lib-compile/spring-jcl-6.2.8.jar" \
  -d classes \
  src/com/openjiuwen/studio/ext/*.java

# On Windows (cmd), change the colons in the -cp above to semicolons, e.g.:
# -cp "lib-compile\mybatis-3.5.17.jar;lib-compile\spring-context-6.2.8.jar;..."

# Copy the AutoConfiguration manifest into classes
mkdir -p classes/META-INF/spring
cp src/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports \
   classes/META-INF/spring/

# Copy the external Mappers (the directory name must match mapper-locations in Section 5)
mkdir -p classes/ext-mapper
cp mapper/*.xml classes/ext-mapper/ 2>/dev/null || true

# Package
jar cf ext/studio-db-ext.jar -C classes .

# Self-check
jar tf ext/studio-db-ext.jar | head
```

Confirm the jar contains all of the following:

- `com/openjiuwen/studio/ext/*.class`
- `META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports`
- (if you did 3.6) `ext-mapper/*.xml`

---

## 5. Write the Configuration Profile

Create `studio-db-ext/config/application-sqlserver.yml`:

```yaml
spring:
  main:
    allow-bean-definition-overriding: true
  sql:
    init:
      mode: never          # Recommended: create tables manually/by script first, then start
      continue-on-error: true
  jpa:
    database-platform: org.hibernate.dialect.SQLServerDialect
    properties:
      hibernate:
        dialect: org.hibernate.dialect.SQLServerDialect
  quartz:
    properties:
      org:
        quartz:
          jobStore:
            driverDelegateClass: org.quartz.impl.jdbcjobstore.MSSQLDelegate

# ext-mapper must come before the built-in mappers (register the databaseId-specific statements
# first to avoid the StrictMap same-id conflict; see Step 3.6)
mybatis:
  mapper-locations:
    - classpath:ext-mapper/*.xml
    - classpath*:mapper/*.xml
    - classpath*:mapper/**/*.xml

pagehelper:
  helper-dialect: sqlserver
  reasonable: true
```

DM (Dameng) / Oracle: replace `hibernate.dialect`, `pagehelper.helper-dialect`, and the Quartz `driverDelegateClass` with the values recommended in the vendor documentation; keep the external Mappers' `databaseId` consistent with what `ExtJdbcUrlDatabaseIdProvider` returns.

---

## 6. Prepare the DDL

### 6.1 Where It Comes From

The product ships **MySQL** table creation scripts, usually inside the manager installation package / image resources:

| File (path in the product) | Content |
|---|---|
| `sql/ddl.sql` (classpath) | manager business tables + the usual QRTZ tables |
| `sql/knowledge-base/ddl.sql` | knowledge base tables |

How to obtain them (either way):

1. Request the two MySQL DDL files from the delivery party  
2. Export the corresponding resources from a deployed `studio-manager` image/install directory (when packaged inside the jar, they are at `classpath:sql/...`)

Once you have them:

1. Translate them into the target database syntax per 6.2  
2. Put them into `studio-db-ext/sql/` (e.g. `ddl_sqlserver.sql`, `ddl_knowledge_sqlserver.sql`)

> Database name: product default deployments often use `agent-builder`; this guide's examples use `agentbuilder`. **Either is fine, as long as the created database name matches the database name in `spring_datasource_url`.**

### 6.2 Common SQL Server Replacements (adapt by comparison)

> The table below is **not exhaustive**. The product DDL (including the knowledge base) contains more MySQL idioms that must be handled during automated or manual translation; the authoritative source is your exported full scripts, verified by actual execution.

| MySQL | SQL Server |
|---|---|
| `` `name` `` | `[name]` or drop the quotes |
| `AUTO_INCREMENT` | `IDENTITY(1,1)` |
| `TINYINT(1)` | `BIT` or `TINYINT` |
| Integer display width (e.g. `INT(11)`) | drop the width (`INT`) |
| `DATETIME` / `TIMESTAMP` | `DATETIME2` |
| `TEXT` / `MEDIUMTEXT` / `LONGTEXT` / `*BLOB` | `NVARCHAR(MAX)` / `VARBINARY(MAX)` etc. |
| `ENUM(...)` | change to `VARCHAR` + constraint, or the target database's equivalent |
| `unsigned` | drop it, or switch to a larger signed type |
| `ENGINE=InnoDB` / `ROW_FORMAT` / table-level `CHARSET` / `COLLATE=utf8mb4_*` | delete |
| Column-level `CHARACTER SET ... COLLATE ...` | delete (table options are often documented, but **strip column-level ones too**) |
| `ON UPDATE CURRENT_TIMESTAMP` | delete or replace with a trigger |
| Inline `UNIQUE KEY` / `KEY ...` / `USING BTREE` | extract into `CREATE UNIQUE INDEX` / `CREATE INDEX` (unnamed indexes need generated names, including QRTZ) |
| `CREATE TABLE IF NOT EXISTS` | use `IF OBJECT_ID(...) IS NULL CREATE TABLE` or a pre-execution tool |
| Individual tables missing `IF NOT EXISTS` (e.g. legacy mapping tables) | add an idempotent wrapper during translation to avoid errors on re-execution |
| One `ALTER` with multiple `ADD COLUMN`s | split into multiple `ALTER`s (some target databases do not support multiple ADDs in one statement) |
| `ADD COLUMN ... AFTER col` | drop `AFTER` (the column-position clause) |
| Repeated migration `ADD COLUMN` (column already in the CREATE TABLE) | use idempotent syntax on the target side (skip if exists); the product tolerates errors via `continue-on-error`, but a pre-created database should not rely on swallowing errors |
| Reserved words used as bare column names (e.g. `value`) | quote them / bracket them (`` `value` `` → `[value]`) |

### 6.3 Translation Example (Single-Table Comparison)

The product's MySQL source (excerpted shape) looks roughly like this:

```sql
CREATE TABLE IF NOT EXISTS `t_common_license_record` (
    `id` varchar(36) NOT NULL,
    `sku_code` varchar(64) NOT NULL,
    `created_date` timestamp NOT NULL,
    PRIMARY KEY (`id`) USING BTREE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci ROW_FORMAT=Dynamic;
```

Translated to SQL Server per 6.2 and written into your `sql/ddl_sqlserver.sql`, the shape is:

```sql
IF OBJECT_ID(N'dbo.t_common_license_record', N'U') IS NULL
BEGIN
CREATE TABLE dbo.t_common_license_record (
    id varchar(36) NOT NULL,
    sku_code varchar(64) NOT NULL,
    created_date datetime2 NOT NULL,
    PRIMARY KEY (id)
);
END;
```

What was actually done for this one table:

- Removed the backticks `` ` ``; use `[]` when needed
- `timestamp` → `datetime2`
- Removed `ENGINE` / `CHARSET` / `COLLATE` / `ROW_FORMAT` / `USING BTREE`
- `CREATE TABLE IF NOT EXISTS` → `IF OBJECT_ID(...) IS NULL` then `CREATE TABLE`

> The complete `ddl_sqlserver.sql` / `ddl_knowledge_sqlserver.sql` require translating all of the product's tables with the same rules; this guide only shows shape examples and does not ship finished scripts. For auto-increment columns also see the mapping table: `AUTO_INCREMENT` → `IDENTITY(1,1)` (e.g. `t_sessions`). Budget time for polishing on the first full translation (roughly 1–2 days in practice, depending on the target database and the degree of automation).

### 6.4 Recommended Execution Order

```text
1) Create the database agentbuilder
2) Run ddl_sqlserver.sql (manager tables + QRTZ)
3) Run ddl_knowledge_sqlserver.sql
4) The DML can start as an empty file
5) Spot checks: table count, whether t_sessions is IDENTITY, whether the QRTZ tables are complete
```

Write the empty DML as `sql/dml_empty.sql` (a single comment line is fine).

> **Important**: it is recommended to set the startup parameter `spring_sql_init_mode=never`, to avoid a half-failed, half-successful startup.

---

## 7. Startup Wrapper Script

Create `studio-db-ext/bin/start-with-ext.sh` (adjust paths to your actual image):

```bash
#!/bin/bash
set -euo pipefail

APP_PATH=${APP_PATH:-/opt/cloud/studio-manager}
EXT_DIR=${EXT_DIR:-/opt/ext}
ACTIVE_PROFILES="${ACTIVE_PROFILES:-manager,sqlserver}"
APP_JAR="${APP_PATH}/app/studio-manager.jar"
# Mount only the extension jar + JDBC driver directory. Never add lib-compile/.
LOADER_PATH="${EXT_DIR}/ext,${EXT_DIR}/lib"

echo "INFO: loader.path=${LOADER_PATH}"
echo "INFO: profiles=${ACTIVE_PROFILES}"
ls -la "${EXT_DIR}/ext" "${EXT_DIR}/lib" || true
# If mybatis/spring jars were mistakenly put into lib/, move them to lib-compile/
# or delete the runtime copies before starting

exec java -Xms512m -Xmx2048m \
  -Dfile.encoding=UTF-8 \
  -Dloader.path="${LOADER_PATH}" \
  -cp "${APP_JAR}" \
  org.springframework.boot.loader.launch.PropertiesLauncher \
  --spring.config.additional-location="${APP_PATH}/config/,optional:${EXT_DIR}/config/" \
  --spring.profiles.active="${ACTIVE_PROFILES}" \
  --logging.config="${APP_PATH}/config/log4j2.xml"
```

```bash
chmod +x studio-db-ext/bin/start-with-ext.sh
```

**Never** use bare `java -jar studio-manager.jar` again, otherwise the extension package cannot get onto the classpath.

> **`loader.path` contents**: `${EXT_DIR}/ext` (extension package) + `${EXT_DIR}/lib` (**only** JDBC drivers). Even if `lib-compile/` is mounted into the container, do not put it into `LOADER_PATH`.

> **Environment variable casing**: some deployments export both `SPRING_DATASOURCE_URL` (uppercase) and `spring_datasource_url` (lowercase). Spring accepts both; if you only change the lowercase one while the uppercase one still points to the old MySQL/MariaDB, the process may end up with "driver already switched, URL still pinned to the old database". In the overlay / `.env` / startup script, **override both sets** (same for URL, username, password, driver).

---

## 8. Wiring It into a Running Manager

### Option A: Docker Compose Overlay (recommended)

Add an overlay file next to the original compose file, e.g. `docker-compose.db-ext.yml`:

```yaml
services:
  studio-manager:
    volumes:
      - /absolute/path/studio-db-ext:/opt/ext:ro
    entrypoint: ["/bin/bash", "/opt/ext/bin/start-with-ext.sh"]
    environment:
      EXT_DIR: /opt/ext
      ACTIVE_PROFILES: manager,sqlserver
      # Lowercase (the style used throughout this document). In production, enable encryption
      # and use a least-privilege business account (not sa).
      spring_datasource_url: jdbc:sqlserver://<db-host>:1433;databaseName=agentbuilder;encrypt=true;trustServerCertificate=false
      spring_datasource_username: <app-db-user>
      spring_datasource_password: "<your-password>"
      spring_datasource_driver_class_name: com.microsoft.sqlserver.jdbc.SQLServerDriver
      # Uppercase: if the original .env / local-dev.env already exports SPRING_DATASOURCE_*,
      # you must override it too, otherwise the process may still connect to the old database
      SPRING_DATASOURCE_URL: jdbc:sqlserver://<db-host>:1433;databaseName=agentbuilder;encrypt=true;trustServerCertificate=false
      SPRING_DATASOURCE_USERNAME: <app-db-user>
      SPRING_DATASOURCE_PASSWORD: "<your-password>"
      SPRING_DATASOURCE_DRIVER_CLASS_NAME: com.microsoft.sqlserver.jdbc.SQLServerDriver
      spring_sql_init_mode: never
      spring_sql_manager_ddl: file:/opt/ext/sql/ddl_sqlserver.sql
      spring_sql_knowledge_ddl: file:/opt/ext/sql/ddl_knowledge_sqlserver.sql
      spring_sql_manager_dml: file:/opt/ext/sql/dml_empty.sql
      spring_sql_knowledge_dml: file:/opt/ext/sql/dml_empty.sql
      # The product's application-manager.yml uses a placeholder:
      #   driverDelegateClass: ${org_quartz_jobStore_driverDelegateClass:...}
      # which is why this environment variable name works; it is not Boot auto-mapping the
      # same-named key into spring.quartz.properties.*.
      # If application-sqlserver.yml already hard-codes MSSQLDelegate, this line can be
      # omitted (either the profile or this variable is enough).
      org_quartz_jobStore_driverDelegateClass: org.quartz.impl.jdbcjobstore.MSSQLDelegate
      SPRING_MAIN_ALLOW_BEAN_DEFINITION_OVERRIDING: "true"
```

Then:

```bash
docker compose -f docker-compose.yml -f docker-compose.db-ext.yml \
  up -d --no-deps --pull never --force-recreate studio-manager
```

> **Connection security**: the above defaults to `encrypt=true;trustServerCertificate=false` with a **non-sa** business account. Only for local / TLS-less test environments may you temporarily switch to `encrypt=false;trustServerCertificate=true`; do not put passwords into committable repositories; production must validate the server certificate and grant minimal database permissions.  
>
> **Rollback**: after removing the overlay / restoring the original `entrypoint`, confirm the extension directory no longer enters `loader.path`, so the SQL Server rewrite logic is not loaded by mistake.

### Option B: Existing Process

1. Put `studio-db-ext` into a fixed directory on the machine  
2. Replace the original start command with `start-with-ext.sh`  
3. Inject the same environment variables as above  

---

## 9. Acceptance (Check Off in Order)

Replace `<host>`, `<token>`, and `<workspace_id>` with your environment's values.

### Data Preparation (Required on an Empty Database, Dialect-Independent)

When a brand-new target database has tables but no business data, list/export operations may "appear to fail", which is easy to misdiagnose as an adaptation problem:

1. **Workspace**: at least one usable workspace; `status` must be a legal value of the product enum (commonly `ENABLE`; writing `ACTIVE` will be rejected by validation — follow the mapper/validation code).  
2. **Membership**: a corresponding `workspace_member` row (or the product's equivalent), so the current user can access the workspace.  
3. **Seed data for listings**: some agents / workflows etc., to verify 9.3 / 9.4.  
4. **Export**: the exported resource's `dsl_path` (or equivalent field) must point to a file that really exists in storage; seeding it as `NULL` causes a 500 when reading the file, unrelated to the SQL dialect.

You can migrate data from an existing MySQL environment or INSERT manually; this guide does not ship seed scripts.

### 9.1 Startup and Dialect

```bash
# Health check
curl -sk http://<host>:31111/health
# Expected: 200

# The logs should contain
# [ExtJdbc] detected SQL Server -> sqlserver
# and Hibernate SQLServerDialect / Quartz MSSQLDelegate (depending on configuration)
docker logs <manager container> 2>&1 | grep -E 'ExtJdbc|SQLServerDialect|MSSQLDelegate|Started'
```

### 9.2 Login / Token (simple-auth Deployment)

```bash
curl -sk 'http://<host>:31111/auth/token?user_id=testUser&project_id=0'
# Expected: {"auth_token":"testUser|0"}
TOKEN='testUser|0'
```

### 9.3 Main-Path Listings (Mind the Parameters)

```bash
WS=<your workspace_id>

# Agents / workflows: use limit/offset
curl -sk -H "X-Auth-Token: $TOKEN" \
  "http://<host>:31111/v1/0/agent-manager/agents?workspace_id=$WS&limit=1&offset=0"

curl -sk -H "X-Auth-Token: $TOKEN" \
  "http://<host>:31111/v1/0/agent-manager/workflows?workspace_id=$WS&limit=2&offset=0"

# Knowledge base: must use the correct path with project_id
curl -sk -H "X-Auth-Token: $TOKEN" \
  "http://<host>:31111/v2/0/agent-manager/knowledge-bases?workspace_id=$WS&limit=10&offset=0"

# Prompt tasks
curl -sk -H "X-Auth-Token: $TOKEN" \
  "http://<host>:31111/v2/0/prompt/tasks?workspace_id=$WS&limit=10&offset=0"
```

All are expected to return **HTTP 200** (the lists may be empty, but there must be no dialect SQL 500).

### 9.4 Pagination

For the same list, `limit=2&offset=0` and `limit=2&offset=2` must both truncate the row count and the two pages' IDs must not overlap.

### 9.5 Import / Export

1. Create or pick a `workflow_id`  
2. `POST .../workflows/export` to get a jsonl file  
3. `POST .../workflows/import?import_workflows=<that workflow_id>&import_tools=` to upload the file  
4. Expect `succeed_len >= 1`  

> `import_workflows` takes an **ID**, not `true`.

### 9.6 Session Table IDENTITY (Optional but Recommended)

Use JDBC to insert into `t_sessions` and call `getGeneratedKeys`, confirming the auto-increment primary key can be retrieved.

### 9.7 MCP Rating Upsert (`ON DUPLICATE` → MERGE)

The product currently has two ODKU statements: the rating `insertRating` (this subsection) and the evaluation `batchInsertEvalResult` (exercised when running evaluation tasks; see the external Mapper in Step 3.6). First ensure there is a rateable MCP server record in the database, then:

```bash
# First call: insert
curl -sk -X POST -H "X-Auth-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"server_id":"<mcp_server_id>","score":"4"}' \
  "http://<host>:31111/v1/0/mcp/server/rating?workspace_id=$WS"
# Expected: HTTP 200

# Second call: update the same (server_id, tenant); it should still succeed and leave only 1 row
curl -sk -X POST -H "X-Auth-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"server_id":"<mcp_server_id>","score":"9"}' \
  "http://<host>:31111/v1/0/mcp/server/rating?workspace_id=$WS"
# Expected: HTTP 200; querying ws_mcp_server_rating for this server shows exactly 1 row with score=9
```

If you get an `ON DUPLICATE` syntax error: the built-in default `insertRating` is still being used (its `_databaseId != 'postgres'` branch) — check whether the jar contains `ext-mapper/McpServerRatingMapperSqlServer.xml` with **`databaseId="sqlserver"`**, whether the `DatabaseIdProvider` returns `sqlserver`, and whether `mapper-locations` includes `ext-mapper` **before** the built-in paths (otherwise you may get a startup-time duplicate, or the external statements may not load at all).

### 9.8 Rollback

Remove the overlay / restore the original environment variables and the original `entrypoint`, and confirm the process can still connect to the original database with `health=200`.

### 9.9 Recommended Additional Checks (Non-Blocking)

| Item | How to check |
|---|---|
| Quartz dialect | The logs contain `MSSQLDelegate`; `QRTZ_SCHEDULER_STATE` has a check-in row |
| List parameters | Pagination uses `limit`/`offset`; do not treat `page_size` as the truncation parameter |
| Workflow DELETE | If it fails and the logs contain `UUID()`, confirm it was rewritten to `NEWID()` |

---

## 10. Troubleshooting (Match Against the Logs)

| Symptom | Handling |
|---|---|
| Started but the extension has no effect | Still using `java -jar`? Switch to PropertiesLauncher; check `loader.path` and the AutoConfiguration manifest inside the jar |
| Spring/MyBatis class conflicts or odd NoSuchMethodError after startup | Check whether the compile-time `mybatis`/`spring-*` jars got mixed into `lib/`; keep only JDBC drivers there, compile-time dependencies stay in `lib-compile/` |
| Driver already switched but the URL is still mariadb/mysql | Override both `SPRING_DATASOURCE_URL` and `spring_datasource_url` (and both casings of username/password/driver) |
| Empty lists / export fails reading a file with 500 | First check §9 "Data Preparation": workspace status, seed data, whether `dsl_path` points to a real file |
| `Invalid column name 'false'` | The Interceptor is not loaded or booleans are not rewritten; check the logs for `[VendorSqlRewrite]` |
| `Invalid column name 'pending'` (or `running` / `pausing` / `retrying`) | The built-in `queryByTaskIdAndStatus` uses double-quoted strings; SQL Server treats them as identifiers. Add the same-id statement from `PeEvaluationTaskMapperSqlServer.xml` with `databaseId="sqlserver"` and single quotes (Step 3.6); **do not** rewrite double quotes globally in the Interceptor |
| Rows with nullable `deleted` go missing | Do not replace `IS NOT true` with `<> 1`; confirm `ISNULL(col,0)<>1` or the external Mapper's `(col IS NULL OR col=0)` |
| Evaluation batch MERGE fails with 10738 | A single VALUES batch exceeds 1000 rows; chunk on the business side or switch to a temp-table approach |
| Evaluation batch MERGE unique-key conflict (triple already exists) | Does `ON` mistakenly use `target.id = source.id`? It must match `(evaluation_task_id, prompt_id, test_num)`, and the `UPDATE` must include `id = source.id` (Step 3.6) |
| `` Incorrect syntax near '`' `` | Add the backtick rewrite |
| Failures related to `UUID()` | Confirm `UUID()`→target-database function is in `rewrite()` |
| `FETCH NEXT 0` | Confirm `clampZeroFetch` takes effect |
| `Incorrect syntax near 'OFFSET'` (no ORDER BY) | A literal bare `LIMIT n` can use `TOP (n)`; with offset or a parameterized bare `LIMIT ?`, add `ORDER BY` (the latter uses `ORDER BY (SELECT NULL) OFFSET 0 FETCH NEXT ?`) |
| Pagination limit/offset row counts wrong or seemingly swapped | After rewriting parameterized `limit ? offset ?`, was `swapLimitOffsetParameterOrder` called; never rewrite a parameterized bare `LIMIT ?` into `TOP (?)` |
| 401 with an empty TOKEN | `TOKEN='testUser\|0'` must be quoted, otherwise `\|` is interpreted by the shell as a pipe |
| `IllegalArgumentException: Bare LIMIT without OFFSET is only supported on SELECT statements` | Bare `LIMIT n`/`LIMIT ?` on `UPDATE`/`DELETE` is rejected on purpose (SQL Server does not accept `LIMIT`/`ORDER BY` in DML); rewrite that DML as an external Mapper (Step 3.6) |
| `FROM_UNIXTIME` / date function errors | The Interceptor usually does not touch these; add an external Mapper with `databaseId` (Step 3.6) using `DATEADD`; confirm `ext-mapper` is in `mapper-locations` and before the built-in paths |
| `ON DUPLICATE KEY UPDATE` syntax error | Complete the two external MERGE statements: `insertRating` and `batchInsertEvalResult`; confirm the Provider returns `sqlserver` |
| Created/updated times off by about 8 hours | Check whether the database/container timezone matches `jackson`'s GMT+8; under the `NOW`→`SYSDATETIME` policy do not mix in `SYSUTCDATETIME` |
| `FOR UPDATE` syntax error | Do not expect the Interceptor to auto-rewrite bare MySQL `FOR UPDATE`; the scheduled tasks rely on Quartz `MSSQLDelegate`; rewrite business SQL to target-database syntax such as `WITH (UPDLOCK)` (external Mapper) |
| duplicate statement id / already contains key | ① `ext-mapper` must be listed first in `mapper-locations`, so the `databaseId`-specific statements register first; ② external statements must not reference a `resultMap` that only exists in the built-in XML (otherwise the dedicated statement goes to pending, the default statement claims the id first, and registering the pending one always conflicts) — copy a resultMap with an independent id into the external XML, see Step 3.6 |
| Imports always succeed 0 | Change `import_*=` to a real resource ID |
| Knowledge base 400 project ID | Use the correct URL with `{project_id}` |
| Tables missing but the process is up | `continue-on-error` swallowed the errors; switch to pre-created tables + `init_mode=never` |
| Plugin-based export missing versions | Sync the tool/version metadata tables; not a dialect problem |
| Windows compilation cannot find classes | Use `;` as the `-cp` separator, not the Linux `:` |

For every SQL 500 that appears: copy the full SQL from the manager logs → add one rewrite rule to the Interceptor **or** add an external Mapper → recompile and repackage → restart.

---

## 11. Switching to DM (Dameng) / Oracle (Same Process)

Only the following items change; every other step stays the same (**there is no** full paste-ready `rewrite()` / DDL like the SQL Server one):

1. **`ExtJdbcUrlDatabaseIdProvider`**: make sure the URL resolves to `dm` / `oracle`  
2. **`VendorSqlRewriteInterceptor.rewrite()`**:  
   - LIMIT → DM may keep it or follow its docs; Oracle typically uses `FETCH FIRST` / `OFFSET…FETCH`; SQL Server must distinguish the presence of `ORDER BY` (`TOP` vs `OFFSET/FETCH`, see Step 3.3)  
   - Quotes, `UUID()`/`SYS_GUID()`, booleans, etc. are adapted per vendor (still never replace a whole upsert with `#{...}` inside the Interceptor)  
   - If the target database runs a high MySQL compatibility mode, the rewrite surface may be small; **DDL translation remains the bulk of the work** (see 6.2)  
3. **External Mappers**: `databaseId` matches the previous step's return value; covers dialect-specific whole statements such as upserts / `FROM_UNIXTIME`  
4. **Profile**: driver class, Hibernate dialect, PageHelper, Quartz delegate, DDL translation rules  
   - **PageHelper**: with no ready-made `dm` enum, if DM supports `LIMIT`, try `helper-dialect: mysql` first  
   - **Quartz**: DM usually works with the default `StdJDBCDelegate`; only SQL Server needs `MSSQLDelegate`  
   - **Hibernate**: DM can use the community `DamengDialect`, or be specified explicitly in the profile  

The acceptance checklist is the same as Section 9. `agent_builder` (Python) remains out of this guide's scope (see the scope notes at the top).

For a DM8 example see **Appendix A** (compatibility mode parameter, database creation, connection, DDL conversion and verification focus; you still need to provide your own driver and the full DDL).

---

## 12. Deliverables Checklist

When you are done you should be able to hand over:

1. `ext/studio-db-ext.jar` (classes + AutoConfiguration; plus `ext-mapper/*.xml` if applicable)  
2. `lib/<jdbc-driver>.jar` (**drivers only**; no mybatis/spring compile-time copies)  
3. `config/application-<vendor>.yml` (including `mybatis.mapper-locations`)  
4. `sql/ddl_*.sql` (already executed successfully on the target database)  
5. `bin/start-with-ext.sh` + compose/environment variable notes (`loader.path` = ext + lib)  
6. Section 9 acceptance screenshots or request logs (health / list 200 / import-export / rating upsert)  

`lib-compile/` is a local compilation convenience directory and **need not** be delivered to production with the runtime package.

---

## Appendix A: DM (Dameng) DM8 Example (Non-Compatible Dialect)

The following serves only as a worked example of a "non-compatible dialect"; other dialects can follow the same methodology by replacing the DDL, dialect id, driver, and dialect components with the target database's counterparts.

> **Terminology alignment**: relative to Studio's default MySQL stack, DM is still a database requiring secondary development / external extension (hence "non-compatible dialect"). This appendix recommends enabling **`COMPATIBLE_MODE=4` (MySQL compatibility)** on DM8 to reduce SQL differences — "non-compatible" means the product does not support it out of the box, while "compatibility mode" refers to a database-side DM configuration.  
> **Choose exactly one `databaseId` strategy; do not mix them**:  
> 1. **Recommended (consistent with this appendix)**: enable `COMPATIBLE_MODE=4`, and **do not** let the external `DatabaseIdProvider` map `jdbc:dm://` to `dm` (keep `null` / use the MySQL Mapper branch); the extension focuses on the driver, DDL, and only a few rewrites if necessary.  
> 2. **If you use the main-text `ExtJdbcUrlDatabaseIdProvider` and it returns `dm`**: you must provide external Mappers with `databaseId="dm"`, and **can no longer** assume "returns null, takes the MySQL branch". In that case the "returns null" wording in Appendix A.3 does not apply — change the Provider or the Mapper.

### A.1 Compatibility Mode

The `COMPATIBLE_MODE` values of DM8:

| Value | Meaning |
|---|---|
| 0 | No compatibility (default) |
| 1 | SQL92 |
| 2 | Oracle |
| 3 | MS SQL Server |
| 4 | MySQL |
| 5 | DM6 |
| 6 | Teradata |
| 7 | PostgreSQL (some versions) |
| 8 | DB2 (some versions) |

Enable MySQL compatibility with **`COMPATIBLE_MODE=4`**. This is a static parameter: after modifying `dm.ini` or executing `SP_SET_PARA_VALUE(2, 'COMPATIBLE_MODE', 4)`, the database must be restarted. Decide it at database creation time.

### A.2 Database Creation Parameters

```text
COMPATIBLE_MODE=4     # MySQL compatible
LENGTH_IN_CHAR=1      # VARCHAR length counted in characters, avoiding byte-based truncation of Chinese
CHARSET=UTF-8         # For the exact value, follow the DM dminit documentation
```

`LENGTH_IN_CHAR` changes the length semantics of `VARCHAR(n)`: MySQL counts characters, DM counts bytes by default. The manager DDL has many `varchar(255)` columns storing Chinese names, which would be truncated when counted in bytes; DM4's "overlong string is truncated rather than rejected" behavior silently loses data.

### A.3 Connection and Configuration

```properties
spring_datasource_url=jdbc:dm://10.0.0.10:5236
spring_datasource_username=AGENT_BUILDER
spring_datasource_password=******
spring_datasource_driver_class_name=dm.jdbc.driver.DmDriver

spring_sql_manager_ddl=file:/opt/studio/sql/ddl_dm.sql
spring_sql_knowledge_ddl=file:/opt/studio/sql/knowledge-base/ddl_dm.sql
spring_sql_init_mode=never

org_quartz_jobStore_driverDelegateClass=org.quartz.impl.jdbcjobstore.StdJDBCDelegate
pagehelper.helper-dialect=mysql
spring.jpa.properties.hibernate.dialect=org.hibernate.dialect.MySQLDialect
```

Notes:

- Do not activate the `postgres` profile. Under this appendix's **recommended path**: no external Provider returning `dm` is enabled (or the Provider returns null for DM URLs), the built-in `JdbcUrlDatabaseIdProvider` also returns null for unrecognized URLs, and the Mappers take the **MySQL branch** (paired with `COMPATIBLE_MODE=4`). If you have enabled the main-text `ExtJdbcUrlDatabaseIdProvider` that returns `dm`, see the "choose one" note at the start of the appendix.
- With `spring_sql_init_mode=never`, `dml.sql` is not executed automatically either; you must load the seed data manually once.
- The DM driver jar (e.g. `DmJdbcDriver18.jar`; follow the vendor's deliverable) must be mounted and loaded via `-cp` / `loader.path` (use `loader.path` when following the main-text extension package approach).
- Hibernate 6.6.8 has no built-in DM dialect; prefer the official DM Hibernate 6.x dialect jar, otherwise use `MySQLDialect` with DM4.
- PageHelper 6.1.0 recognizes `jdbc:dm://` as `dm` (Oracle-dialect pagination); with MySQL compatibility mode, force `pagehelper.helper-dialect=mysql`.

### A.4 DDL Conversion Focus

For `sql/ddl.sql` and `sql/knowledge-base/ddl.sql`:

| MySQL syntax | Handling |
|---|---|
| `ENGINE=InnoDB` | delete |
| `DEFAULT CHARSET` / `COLLATE=utf8mb4_*` | delete |
| `ROW_FORMAT=Dynamic` | delete |
| `USING BTREE` | delete; rewrite indexes in DM syntax |
| `AUTO_INCREMENT` | `IDENTITY(1,1)` |
| `TINYINT(1)` | `BIT` / `TINYINT` |
| `DATETIME` | `TIMESTAMP` |
| `MEDIUMTEXT` / `LONGTEXT` / `TEXT` | `CLOB` / `TEXT` |
| `JSON` | `CLOB` / `TEXT` (manager does not use JSON functions) |
| Inline `COMMENT '...'` | `COMMENT ON COLUMN ...`, or verify whether DM4 accepts inline comments |
| `UNSIGNED` | drop it or enlarge the type |
| `ENUM(...)` | `VARCHAR + CHECK` |
| `UNIQUE KEY` / `KEY ... USING BTREE` | `CREATE UNIQUE INDEX` / `CREATE INDEX` |
| `ON UPDATE CURRENT_TIMESTAMP` | if DM4 does not support it, drop it and compensate with a trigger |

Rough scale: about 100 manager tables + 15 knowledge base tables + 11 QRTZ tables. It is recommended that a script performs 80%~90% of the mechanical replacements, followed by manual review of indexes, auto-increment, comments, defaults, and column lengths.

### A.5 DM Verification Focus

- `LIMIT n`, `LIMIT offset,count`;
- `ON DUPLICATE KEY UPDATE` + `VALUES(col)`;
- Backtick identifiers;
- `FROM_UNIXTIME`, `UUID()`, `NOW()`;
- Multi-argument `CONCAT`, boolean literals, `LIKE ... ESCAPE '/'`;
- JPA `t_sessions` auto-increment + `getGeneratedKeys`;
- Quartz `SELECT ... FOR UPDATE`;
- Writing base64 seed data into CLOBs;
- Whether `ON UPDATE CURRENT_TIMESTAMP` takes effect.

If any of the above fails, handle it via the main text's Step 3.3 (`rewrite`) / 3.6 (external Mapper) and the Section 6 DDL process.

---

## Appendix B: Open Configuration Quick Reference

| Configuration item | Purpose |
|---|---|
| `spring_datasource_url` | JDBC URL (if `SPRING_DATASOURCE_URL` exists in the environment, **override both casings**) |
| `spring_datasource_username` / `password` | Account credentials (same as above; also mind `SPRING_DATASOURCE_USERNAME` / `PASSWORD`) |
| `spring_datasource_driver_class_name` | Driver class (same as above; also mind `SPRING_DATASOURCE_DRIVER_CLASS_NAME`) |
| `spring_sql_manager_ddl` / `knowledge_ddl` | DDL files |
| `spring_sql_manager_dml` / `knowledge_dml` | DML files |
| `spring_sql_init_mode` | `always` / `never` |
| `org_quartz_jobStore_driverDelegateClass` | Quartz dialect |
| `pagehelper.helper-dialect` | Pagination dialect |
| `spring.jpa.properties.hibernate.dialect` | JPA dialect |
| `spring.profiles.active` | e.g. `manager,sqlserver` or `manager,dm` |
| `spring.config.additional-location` | External config directory |
| `-Dloader.path` | `ext/` (extension jar) + `lib/` (JDBC drivers only); never include `lib-compile/` |
| `mybatis.mapper-locations` | Include `classpath:ext-mapper/*.xml` (before the built-in `classpath*:mapper/...`, so the `databaseId`-specific statements register first) |
