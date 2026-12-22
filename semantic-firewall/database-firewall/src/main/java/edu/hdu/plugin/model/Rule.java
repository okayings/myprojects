package edu.hdu.plugin.model;

import lombok.Data;
import lombok.ToString;

@Data
@ToString
public class Rule {
    private Long id;

    private String rule;

    private String sqlText;

    private Integer injectType;

    private Long timestamp;
}