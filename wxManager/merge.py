import os
import sqlite3

from wxManager.log import logger


def table_exists(conn, table_name):
    """检查表是否存在"""
    cursor = conn.cursor()
    cursor.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
    return cursor.fetchone()[0] > 0


def get_create_statements(conn, table_name, object_type, schema=''):
    """获取指定表的 CREATE TABLE 或 CREATE INDEX 语句（schema 非空时读附加库的 schema）"""
    prefix = f'{schema}.' if schema else ''
    cursor = conn.cursor()
    cursor.execute(f"SELECT sql FROM {prefix}sqlite_master WHERE type=? AND tbl_name=?", (object_type, table_name))
    return [row[0] for row in cursor.fetchall() if row[0]]  # 过滤掉 None 值


def _qi(name):
    """标识符安全引用（表名/列名来自 sqlite_master，仍统一加引号防特殊字符破坏 SQL）"""
    return '"' + str(name).replace('"', '""') + '"'


def _attach_src(src_conn, db_path, alias='merge_src'):
    src_conn.execute(f"ATTACH DATABASE ? AS {alias}", (db_path,))


def _detach_src(src_conn, alias='merge_src'):
    try:
        src_conn.execute(f"DETACH DATABASE {alias}")
    except sqlite3.Error:
        pass


def increase_data(db_path, src_cursor, src_conn, table_name, col_name, col_index=-1, exclude_column=''):
    """
    将db_path数据库的内容增量写入src_conn数据库中（SQL 端差集，不在内存比对全表）
    @param db_path: 新的数据库路径
    @param src_cursor: 待写入数据库游标
    @param src_conn: 待写入数据库连接
    @param table_name: 待写入的表名
    @param col_name: 根据该列进行判断是否是新增数据
    @param col_index: 待写入的列号（保留参数兼容旧调用，仅用于校验）
    @param exclude_column: 是否不考虑某一列（针对某一列是自增ID的表）
    @return:
    """
    if not (os.path.exists(db_path) or os.path.isfile(db_path)):
        print(f'{db_path} 不存在')
        return
    if not src_cursor or not src_conn:
        print(f'{db_path} 数据库连接无效，增量解析失败')
        return

    try:
        if not table_exists(src_conn, table_name):
            # 复制表结构与索引（从新库的附加 schema 取建表语句）
            _attach_src(src_conn, db_path)
            create_table_sql = get_create_statements(src_conn, table_name, "table", schema='merge_src')
            if create_table_sql:
                src_conn.execute(create_table_sql[0])  # 执行 CREATE TABLE 语句
                print(f"表 {table_name} 结构已复制")
            # 复制索引
            create_index_sql_list = get_create_statements(src_conn, table_name, "index", schema='merge_src')
            for create_index_sql in create_index_sql_list:
                src_conn.execute(create_index_sql)  # 执行 CREATE INDEX 语句
                print(f"索引已复制: {create_index_sql}")
            _detach_src(src_conn)

        # 获取列名
        src_cursor.execute(f"PRAGMA table_info({_qi(table_name)})")
        columns_info = src_cursor.fetchall()
        column_names = [info[1] for info in columns_info]
        if columns_info and exclude_column:
            try:
                exclude_col_index = column_names.index(exclude_column)
            except ValueError:
                print(f"错误: 列 {exclude_column} 在表 {table_name} 中不存在")
                return
            column_names = column_names[:exclude_col_index] + column_names[exclude_col_index + 1:]
        if col_index == -1:
            try:
                column_names.index(col_name)
            except ValueError:
                print(f"错误: 列 {col_name} 在表 {table_name} 中不存在")
                return

        # ATTACH 源库，SQL 端差集插入：目标有、本库没有的行
        _attach_src(src_conn, db_path)
        try:
            cols = ', '.join(_qi(c) for c in column_names)
            insert_query = f"""
                INSERT INTO main.{_qi(table_name)} ({cols})
                SELECT {', '.join('s.' + _qi(c) for c in column_names)}
                FROM merge_src.{_qi(table_name)} s
                WHERE NOT EXISTS (
                    SELECT 1 FROM main.{_qi(table_name)} m
                    WHERE m.{_qi(col_name)} IS s.{_qi(col_name)}
                )
            """
            cur = src_conn.execute(insert_query)
            src_conn.commit()
            if cur.rowcount > 0:
                print(f"{cur.rowcount} 行已插入到 {table_name} 表中")
        finally:
            _detach_src(src_conn)
    except sqlite3.Error as e:
        try:
            src_conn.rollback()
        except sqlite3.Error:
            pass
        print(f"{db_path} 数据库操作错误: {e}")
        logger.warning(f'合并 {table_name} 出错: {e}')


def increase_update_data(db_path, src_cur, src_conn, table_name, col_name, col_index=-1, exclude_first_column=False):
    """
    将 db_path 数据库的内容增量写入 src_conn 连接的数据库，如果有冲突则删除旧数据并更新
    （SQL 端差集：整行不一致的键才 DELETE+INSERT，不在内存比对全表）
    """
    if not (os.path.exists(db_path) or os.path.isfile(db_path)):
        print(f'{db_path} 不存在')
        return

    try:
        if not table_exists(src_conn, table_name):
            # 复制表结构与索引（从新库的附加 schema 取建表语句）
            _attach_src(src_conn, db_path)
            create_table_sql = get_create_statements(src_conn, table_name, "table", schema='merge_src')
            if create_table_sql:
                src_conn.execute(create_table_sql[0])  # 执行 CREATE TABLE 语句
                print(f"表 {table_name} 结构已复制")
            # 复制索引
            create_index_sql_list = get_create_statements(src_conn, table_name, "index", schema='merge_src')
            for create_index_sql in create_index_sql_list:
                src_conn.execute(create_index_sql)  # 执行 CREATE INDEX 语句
                print(f"索引已复制: {create_index_sql}")
            _detach_src(src_conn)

        # 获取列名
        src_cur.execute(f"PRAGMA table_info({_qi(table_name)})")
        columns_info = src_cur.fetchall()
        if exclude_first_column:
            columns_info = columns_info[1:]

        column_names = [info[1] for info in columns_info]
        num_columns = len(column_names)
        if num_columns == 0:
            print(f"错误: 表 {table_name} 无可用列")
            return
        if col_index == -1:
            try:
                column_names.index(col_name)
            except ValueError:
                print(f"错误: 列 {col_name} 在 {table_name} 表中不存在。")
                return

        _attach_src(src_conn, db_path)
        try:
            # 整行比对（IS 为 NULL 安全比较）：键相同但任一列不一致 => 需要更新
            row_diff = ' AND '.join(
                f'm.{_qi(c)} IS s.{_qi(c)}' for c in column_names if c != col_name
            ) or '1=1'
            cols = ', '.join(_qi(c) for c in column_names)
            # 1) 找出需要更新的键，落入临时表（避免大 IN 列表）
            src_conn.execute("DROP TABLE IF EXISTS temp._merge_upd_keys")
            src_conn.execute(f"""
                CREATE TEMP TABLE _merge_upd_keys AS
                SELECT DISTINCT s.{_qi(col_name)} AS k
                FROM merge_src.{_qi(table_name)} s
                WHERE NOT EXISTS (
                    SELECT 1 FROM main.{_qi(table_name)} m
                    WHERE m.{_qi(col_name)} IS s.{_qi(col_name)} AND {row_diff}
                )
            """)
            # 2) 删旧行
            src_conn.execute(
                f"DELETE FROM main.{_qi(table_name)} WHERE {_qi(col_name)} IN (SELECT k FROM _merge_upd_keys)")
            # 3) 插入新库版本
            cur = src_conn.execute(f"""
                INSERT INTO main.{_qi(table_name)} ({cols})
                SELECT {', '.join('s.' + _qi(c) for c in column_names)}
                FROM merge_src.{_qi(table_name)} s
                WHERE s.{_qi(col_name)} IN (SELECT k FROM _merge_upd_keys)
            """)
            src_conn.commit()
            if cur.rowcount > 0:
                print(f"{cur.rowcount} 行已更新到 {table_name} 表中。")
            src_conn.execute("DROP TABLE IF EXISTS temp._merge_upd_keys")
        finally:
            _detach_src(src_conn)
    except sqlite3.Error as e:
        try:
            src_conn.rollback()
        except sqlite3.Error:
            pass
        print(f"{db_path} 数据库操作错误: {e}")
        logger.warning(f'合并更新 {table_name} 出错: {e}')


if __name__ == "__main__":
    # 源数据库文件列表
    source_databases = ["Msg0/MSG2.db", "Msg/MSG2.db", "Msg/MSG3.db"]
