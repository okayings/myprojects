package edu.hdu.service.impl;

import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import edu.hdu.mapper.RuleMapper;
import edu.hdu.model.Rule;
import edu.hdu.service.RuleService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

@Service
public class RuleServiceImpl extends ServiceImpl<RuleMapper,Rule> implements RuleService {

    @Autowired
    private RuleMapper ruleMapper;
}
