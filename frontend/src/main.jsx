import React from 'react'
import { createRoot } from 'react-dom/client'
import { ConfigProvider, App as AntApp } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import dayjs from 'dayjs'
import 'dayjs/locale/zh-cn'
import App from './App'
import './styles.css'

dayjs.locale('zh-cn')

const FONT_FAMILY = '"Segoe UI", "PingFang SC", "Microsoft YaHei", "Source Han Sans SC", "Noto Sans CJK SC", sans-serif'

createRoot(document.getElementById('root')).render(
  <ConfigProvider
    locale={zhCN}
    theme={{
      token: {
        colorPrimary: '#1c4d5c',
        colorInfo: '#1c4d5c',
        colorSuccess: '#1e6b52',
        colorWarning: '#9a6212',
        colorError: '#b0392b',
        colorText: '#1b1f24',
        colorTextSecondary: '#4f5761',
        colorTextTertiary: '#646c76',
        colorTextDescription: '#4f5761',
        colorTextPlaceholder: '#6b737d',
        colorBorder: '#d9d7d0',
        colorBorderSecondary: '#e8e6e0',
        colorBgLayout: '#f2f1ed',
        colorBgContainer: '#ffffff',
        colorFillAlter: '#f8f7f4',
        colorFillSecondary: '#f1f0eb',
        borderRadius: 4,
        borderRadiusSM: 3,
        borderRadiusLG: 6,
        borderRadiusXS: 2,
        controlHeight: 30,
        controlHeightSM: 26,
        controlHeightLG: 36,
        fontSize: 13,
        fontSizeSM: 12,
        lineHeight: 1.5,
        fontFamily: FONT_FAMILY,
        boxShadow: '0 1px 0 rgba(24, 28, 33, 0.02)',
        boxShadowSecondary: '0 4px 14px rgba(24, 28, 33, 0.10)',
        wireframe: false,
      },
      components: {
        Layout: {
          headerBg: '#fbfaf7',
          bodyBg: '#f2f1ed',
          siderBg: '#eceae4',
          headerHeight: 48,
          headerPadding: '0 16px',
        },
        Menu: {
          itemHeight: 32,
          itemBorderRadius: 3,
          itemMarginBlock: 1,
          itemMarginInline: 6,
          itemPaddingInline: 10,
          iconSize: 14,
          collapsedIconSize: 15,
          itemColor: '#424952',
          itemSelectedBg: '#1d343d',
          itemSelectedColor: '#ffffff',
          itemHoverBg: 'rgba(27, 31, 36, 0.06)',
          groupTitleColor: '#625f58',
          groupTitleFontSize: 10,
          activeBarBorderWidth: 0,
          subMenuItemBg: 'transparent',
        },
        Table: {
          headerBg: '#f7f6f2',
          headerColor: '#4f5761',
          headerSplitColor: 'transparent',
          borderColor: '#e8e6e0',
          rowHoverBg: '#f8f7f3',
          rowSelectedBg: '#edf3f4',
          rowSelectedHoverBg: '#e7f0f2',
          footerBg: '#faf9f6',
          cellPaddingBlock: 7,
          cellPaddingInline: 10,
          cellPaddingBlockSM: 6,
          cellPaddingInlineSM: 8,
          cellFontSize: 12.5,
          cellFontSizeSM: 12,
        },
        Card: {
          borderRadiusLG: 6,
          headerFontSize: 13,
          headerHeight: 38,
          headerHeightSM: 34,
          headerBg: 'transparent',
          bodyPadding: 12,
          bodyPaddingSM: 10,
        },
        Button: {
          fontWeight: 500,
          primaryShadow: 'none',
          defaultShadow: 'none',
          dangerShadow: 'none',
          paddingInline: 11,
          paddingInlineSM: 8,
          contentFontSize: 13,
          contentFontSizeSM: 12,
          defaultColor: '#2e343b',
          defaultBg: '#ffffff',
          defaultBorderColor: '#cbc9c1',
          defaultHoverBg: '#f6f5f1',
          defaultHoverColor: '#1b1f24',
          defaultHoverBorderColor: '#9a9890',
          defaultActiveBg: '#efeee9',
          textHoverBg: 'rgba(27, 31, 36, 0.05)',
        },
        Input: {
          activeShadow: '0 0 0 2px rgba(28, 77, 92, 0.14)',
          hoverBorderColor: '#8aa5ac',
          activeBorderColor: '#1c4d5c',
          paddingInlineSM: 8,
          paddingBlockSM: 3,
        },
        InputNumber: {
          activeShadow: '0 0 0 2px rgba(28, 77, 92, 0.14)',
          hoverBorderColor: '#8aa5ac',
          activeBorderColor: '#1c4d5c',
        },
        Select: {
          optionSelectedBg: '#e6eff0',
          optionActiveBg: '#f4f3ef',
          hoverBorderColor: '#8aa5ac',
          activeBorderColor: '#1c4d5c',
          activeOutlineColor: 'rgba(28, 77, 92, 0.14)',
        },
        Tabs: {
          horizontalItemPadding: '7px 0',
          horizontalItemGutter: 16,
          horizontalMargin: '0 0 8px 0',
          titleFontSize: 12.5,
          titleFontSizeSM: 12,
          inkBarColor: '#1c4d5c',
          itemColor: '#4f5761',
          itemHoverColor: '#1c4d5c',
          itemSelectedColor: '#1b1f24',
        },
        Tag: {
          borderRadiusSM: 3,
          defaultBg: '#f3f2ee',
          defaultColor: '#525a64',
        },
        Switch: {
          trackHeight: 18,
          trackMinWidth: 34,
          handleSize: 14,
          trackPadding: 2,
        },
        Modal: {
          contentBg: '#ffffff',
          headerBg: '#fbfaf7',
          footerBg: '#faf9f6',
          titleFontSize: 14,
          borderRadiusLG: 6,
        },
        Alert: {
          borderRadiusLG: 4,
          defaultPadding: '6px 10px',
          withDescriptionPadding: '8px 10px',
        },
        Form: {
          labelFontSize: 12,
          labelColor: '#4a525c',
          itemMarginBottom: 10,
          verticalLabelPadding: '0 0 4px',
        },
        Statistic: {
          titleFontSize: 11,
          contentFontSize: 18,
        },
        Pagination: {
          itemSize: 26,
          itemSizeSM: 24,
        },
        Dropdown: {
          paddingBlock: 4,
        },
        Tooltip: {
          colorBgSpotlight: '#1d2227',
          borderRadius: 3,
        },
      },
    }}
  >
    <AntApp>
      <App />
    </AntApp>
  </ConfigProvider>,
)