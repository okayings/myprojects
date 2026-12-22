package edu.hdu.model;

import lombok.Data;
import lombok.ToString;

import java.time.LocalDateTime;

@Data
@ToString
public class Rule {
    private Long id;

    private String rule;

    private String sqlText;

    private Integer injectType;

    private Long timestamp;
}