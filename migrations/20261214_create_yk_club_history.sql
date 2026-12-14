CREATE TABLE IF NOT EXISTS yk_club_history (
    historyNo INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    clubNo INT NOT NULL,
    periodNo INT NULL,
    historyDate VARCHAR(20) NULL,
    category VARCHAR(40) NOT NULL DEFAULT '주요이력',
    title VARCHAR(200) NOT NULL,
    content TEXT NULL,
    sortNo INT NOT NULL DEFAULT 0,
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modDate DATETIME NULL,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    INDEX idx_yk_club_history_club (clubNo, attrib, sortNo, historyDate)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
